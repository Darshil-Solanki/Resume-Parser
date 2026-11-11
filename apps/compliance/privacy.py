"""Data-subject rights and retention: erasure across every store with verification,
access export, consent withdrawal, nightly retention purge."""

import io
import json
import zipfile
from datetime import timedelta
from typing import Any

import structlog
from django.conf import settings
from django.core.files.storage import storages
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Membership, Organization, Role, User
from apps.candidates.models import Candidate
from apps.compliance.models import AuditEvent, DataSubjectRequest, SuppressionEntry
from apps.compliance.services import record_event
from apps.documents.models import Document, ProcessingRun

log = structlog.get_logger(__name__)
DSAR_DUE_DAYS = 30
RETENTION_WARNING_DAYS = 14


def open_request(
    c: Candidate, *, kind: str, user: User | None, reason: str = ""
) -> DataSubjectRequest:
    req = DataSubjectRequest.objects.create(
        org_id=c.org_id,
        candidate_id=c.pk,
        kind=kind,
        requested_by_id=getattr(user, "pk", None),
        reason=reason[:300],
        due_at=timezone.now() + timedelta(days=DSAR_DUE_DAYS),
    )
    record_event(
        org=c.org_id,
        actor=user,
        action=f"dsar.{kind}_opened",
        target_type="compliance.datasubjectrequest",
        target_id=str(req.pk),
        metadata={"candidate_id": str(c.pk)},
    )
    return req


def complete_rectification(req: DataSubjectRequest, *, user: User | None) -> DataSubjectRequest:
    """Close a rectification request once the profile has been corrected (edits themselves are
    recorded field by field in the candidate's correction history)."""
    if req.kind != DataSubjectRequest.Kind.RECTIFICATION or req.status != req.Status.OPEN:
        return req
    req.status, req.completed_at = req.Status.COMPLETED, timezone.now()
    req.save(update_fields=["status", "completed_at"])
    record_event(
        org=req.org_id,
        actor=user,
        action="dsar.rectification_completed",
        target_type="compliance.datasubjectrequest",
        target_id=str(req.pk),
        metadata={"candidate_id": str(req.candidate_id)},
    )
    return req


def upcoming_purges(org: Any, *, days: int = 30, now: Any = None) -> Any:
    """Candidates whose retention period ends within ``days`` (the retention task erases them
    when it does)."""
    now = now or timezone.now()
    return (
        Candidate.objects.for_org(org)
        .filter(retention_until__lte=now + timedelta(days=days))
        .order_by("retention_until")
    )


# --- erasure -------------------------------------------------------------------------------------


def erase_candidate(
    c: Candidate, *, actor: User | None, reason: str, suppress: bool
) -> dict[str, Any]:
    """Delete the candidate everywhere: documents (crypto-shred + blobs), derived rows
    (cascade), match results, vectors. Optionally add a suppression entry so the person is not
    re-ingested. Audit events are kept (identifiers only)."""
    from apps.documents.services import delete_document
    from apps.search.vector import VectorStoreUnavailableError, get_repository

    org_id, cand_id = c.org_id, c.pk
    hashes = list(c.email_hashes) + list(c.phone_hashes)
    docs = list(Document.objects.for_org(org_id).filter(candidate=c))
    storage_keys = [d.storage_key for d in docs]
    with transaction.atomic():
        for d in docs:
            delete_document(d, actor=actor, reason=f"erasure:{reason}")
        if suppress:
            for h in hashes:
                SuppressionEntry.objects.get_or_create(
                    org_id=org_id, value_hash=h, defaults={"reason": reason[:60]}
                )
        c.delete()  # cascades: experiences, skills, education, corrections, match results...
        record_event(
            org=org_id,
            actor=actor,
            action="candidate.erased",
            target_type="candidates.candidate",
            target_id=str(cand_id),
            metadata={"reason": reason, "documents": len(docs), "suppressed": suppress},
        )
    # Blob deletion is normally deferred to commit; erasure does it explicitly (idempotent) so
    # verification below observes the final state even inside an outer transaction.
    for key in storage_keys:
        storages["documents"].delete(key)
    vector_ok = True
    try:
        get_repository().delete_candidate(org_id, cand_id)
    except VectorStoreUnavailableError:
        vector_ok = False  # the outbox 'delete' event (from enqueue_delete) retries
        from apps.core.models import OutboxEvent

        OutboxEvent.objects.create(
            org_id=org_id, aggregate_type="candidate", aggregate_id=cand_id, event_type="delete"
        )
    return verify_erasure(org_id, cand_id, storage_keys, vector_attempted=vector_ok)


def verify_erasure(
    org_id: Any, cand_id: Any, storage_keys: list[str], vector_attempted: bool = True
) -> dict[str, Any]:
    from apps.matching.models import PipelineEntry
    from apps.search.vector import VectorStoreUnavailableError, get_repository

    checks: dict[str, Any] = {
        "candidate_row": not Candidate.objects.unscoped().filter(pk=cand_id).exists(),
        "pipeline": not PipelineEntry.objects.unscoped().filter(candidate_id=cand_id).exists(),
        "documents": not Document.objects.unscoped().filter(candidate_id=cand_id).exists(),
        "blobs": not any(storages["documents"].exists(k) for k in storage_keys),
    }
    try:
        checks["vectors"] = get_repository().count_candidate(cand_id) == 0
    except VectorStoreUnavailableError:
        checks["vectors"] = False
    checks["vector_delete_attempted"] = vector_attempted
    checks["ok"] = all(v for k, v in checks.items() if k != "vector_delete_attempted")
    checks["verified_at"] = timezone.now().isoformat()
    return checks


def complete_erasure(req: DataSubjectRequest, *, actor: User | None) -> DataSubjectRequest:
    c = Candidate.objects.unscoped().filter(pk=req.candidate_id).first()
    if c is None:
        req.verification = verify_erasure(req.org_id, req.candidate_id, [])
    else:
        req.verification = erase_candidate(
            c, actor=actor, reason="data_subject_request", suppress=True
        )
    req.status = (
        DataSubjectRequest.Status.COMPLETED
        if req.verification["ok"]
        else DataSubjectRequest.Status.FAILED
    )
    req.completed_at = timezone.now()
    req.save()
    record_event(
        org=req.org_id,
        actor=actor,
        action=f"dsar.erasure_{req.status}",
        target_type="compliance.datasubjectrequest",
        target_id=str(req.pk),
        metadata={"verification": req.verification},
    )
    return req


def withdraw_consent(c: Candidate, *, actor: User | None) -> DataSubjectRequest:
    req = open_request(
        c, kind=DataSubjectRequest.Kind.ERASURE, user=actor, reason="consent_withdrawn"
    )
    return complete_erasure(req, actor=actor)


# --- access export ------------------------------------------------------------------------------


def export_candidate(c: Candidate, *, actor: User | None) -> bytes:
    """Zip: profile.json (everything we hold, contacts decrypted), processing history,
    AI assessments involving the candidate, audit trail, and original files."""
    from apps.documents.services import read_blob
    from apps.matching.models import MatchResult, PipelineEntry

    docs = list(Document.objects.for_org(c.org_id).filter(candidate=c))

    def rows(qs: Any, fields: list[str]) -> list[dict[str, Any]]:
        return [{f: getattr(o, f) for f in fields} for o in qs]

    profile = {
        "candidate_id": str(c.pk),
        "full_name": c.full_name,
        "emails": c.emails,
        "phones": c.phones,
        "headline": c.headline,
        "summary": c.summary,
        "location": {"city": c.location_city, "country": c.location_country},
        "links": c.links,
        "languages": c.languages,
        "legal_basis": c.legal_basis,
        "retention_until": c.retention_until,
        "created_at": c.created_at,
        "experiences": rows(
            c.experiences.all(),
            [
                "title",
                "company",
                "start_year",
                "start_month",
                "end_year",
                "end_month",
                "is_current",
                "description",
                "source",
            ],
        ),
        "education": rows(
            c.education.all(),
            ["institution", "degree", "field", "start_year", "end_year", "source"],
        ),
        "skills": rows(c.skills.all(), ["name", "months", "source"]),
        "corrections": rows(
            c.corrections.all(), ["field_path", "old_value", "new_value", "created_at"]
        ),
    }
    processing = [
        {
            "document": d.original_filename,
            "source": d.source,
            "state": d.state,
            "uploaded_at": d.created_at,
            "runs": rows(
                ProcessingRun.objects.for_org(c.org_id).filter(document=d),
                ["stage", "status", "started_at", "error_code"],
            ),
        }
        for d in docs
    ]
    assessments = [
        {
            "job": r.run.job.title,
            "run_at": r.run.created_at,
            "rank": r.rank,
            "ai_score": r.ai_score,
            "baseline_score": r.baseline_score,
            "ai_assessment": r.ai_output_validated,
            "card_shown_to_ai": r.card,
        }
        for r in MatchResult.objects.for_org(c.org_id)
        .filter(candidate=c)
        .select_related("run", "run__job")
    ]
    decisions = [
        {
            "job": e.job.title,
            "stage": e.stage,
            "shortlisted_at": e.created_at,
            "history": rows(e.events.all(), ["created_at", "from_stage", "to_stage", "note"]),
        }
        for e in PipelineEntry.objects.for_org(c.org_id).filter(candidate=c).select_related("job")
    ]
    audit = rows(
        AuditEvent.objects.filter(org_id=c.org_id, target_id=str(c.pk)),
        ["created_at", "action", "actor_type"],
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        dump = lambda o: json.dumps(o, indent=2, default=str)  # noqa: E731
        zf.writestr("profile.json", dump(profile))
        zf.writestr("processing.json", dump(processing))
        zf.writestr("ai_assessments.json", dump(assessments))
        zf.writestr("hiring_decisions.json", dump(decisions))
        zf.writestr("audit_trail.json", dump(audit))
        for d in docs:
            zf.writestr(f"documents/{d.pk}_{d.original_filename}", read_blob(d))
        zf.writestr("README.txt", "Export of all personal data held about this candidate.\n")
    record_event(org=c.org_id, actor=actor, action="dsar.access_exported", target=c)
    return buf.getvalue()


# --- retention ------------------------------------------------------------------------------------


def _notify_admins(org: Organization, count: int) -> None:
    emails = list(
        Membership.objects.filter(org=org, role__in=[Role.OWNER, Role.ADMIN]).values_list(
            "user__email", flat=True
        )
    )
    if emails and count:
        send_mail(
            f"[Resume Intelligence] {count} candidate(s) will be deleted in "
            f"{RETENTION_WARNING_DAYS} days",
            "These profiles reach the end of your retention period. Any new activity "
            "(edit, new resume) extends retention.",
            settings.DEFAULT_FROM_EMAIL,
            emails,
            fail_silently=True,
        )


def run_retention(now: Any = None) -> dict[str, int]:
    now = now or timezone.now()
    warned = purged = 0
    for org in Organization.objects.all():
        upcoming = Candidate.objects.for_org(org).filter(
            retention_until__lte=now + timedelta(days=RETENTION_WARNING_DAYS),
            retention_until__gt=now,
            retention_warning_sent_at__isnull=True,
        )
        n = upcoming.update(retention_warning_sent_at=now)
        if n:
            _notify_admins(org, n)
            record_event(org=org, action="retention.warning", metadata={"count": n})
            warned += n
        for c in Candidate.objects.for_org(org).filter(retention_until__lte=now).iterator():
            erase_candidate(c, actor=None, reason="retention_expired", suppress=False)
            purged += 1
    if warned or purged:
        log.info("retention.run", warned=warned, purged=purged)
    return {"warned": warned, "purged": purged}
