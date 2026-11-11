"""Candidate graph: create/update from parsed documents, dedupe/link, human edits, merges."""

import re
from datetime import timedelta
from typing import Any

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from rapidfuzz import fuzz

from apps.accounts.models import User
from apps.candidates.models import (
    Candidate,
    CandidateSkill,
    Certification,
    CorrectionLog,
    Education,
    Experience,
    MergeSuggestion,
    Source,
)
from apps.compliance.models import SuppressionEntry
from apps.compliance.services import record_event
from apps.core import crypto
from apps.documents.models import Document, ExtractedText
from apps.ingestion.errors import ErrorCode, PermanentError
from apps.parsing.extract import SIMHASH_PREFILTER_DISTANCE, hamming
from apps.parsing.services import LOW_CONFIDENCE, current_profile

NEAR_DUP_RATIO = 95
NAME_MATCH_RATIO = 90

# Scalar candidate fields a human can edit; edits are never overwritten by re-parsing.
EDITABLE_FIELDS = {
    "full_name",
    "headline",
    "summary",
    "current_title",
    "location_city",
    "location_country",
}
REVIEW_FLAGS = {
    "hidden_text",
    "prompt_injection_suspected",
    "end_before_start",
    "start_in_future",
    "unverified_items_dropped",
}


def _retention_until(org: Any) -> Any:
    return timezone.now() + timedelta(days=int(org.setting("retention_days") or 180))


# Shortening the retention period never deletes anyone sooner than this, so admins still get
# the usual warning e-mail before the retention job erases them.
RETENTION_MIN_NOTICE_DAYS = 14


@transaction.atomic
def apply_retention_policy(org: Any, days: int) -> int:
    """Recompute ``retention_until`` for the org's candidates after the retention period
    changes (last activity + days, but at least RETENTION_MIN_NOTICE_DAYS from now)."""
    from django.db.models import F

    now = timezone.now()
    qs = Candidate.objects.for_org(org).exclude(status=Candidate.Status.PENDING_DELETION)
    n = qs.update(
        retention_until=F("last_activity_at") + timedelta(days=days),
        retention_warning_sent_at=None,
    )
    floor = now + timedelta(days=RETENTION_MIN_NOTICE_DAYS)
    qs.filter(retention_until__lt=floor).update(retention_until=floor)
    return n


def _names_differ(a: str, b: str) -> bool:
    """True when both names are known and clearly belong to different people."""
    return bool(a and b) and fuzz.token_sort_ratio(a.lower(), b.lower()) < NAME_MATCH_RATIO


Conflict = tuple[Candidate, str]  # (existing profile, how it matched)


def _find_existing(
    doc: Document, profile: dict[str, Any]
) -> tuple[Candidate | None, str, list[Conflict]]:
    """Find the profile this document belongs to.

    A match on email, phone or near-identical text is only accepted when the names agree (or
    one is missing). A match with a clearly different name is returned as a conflict instead:
    the caller creates a separate profile and asks a human whether they are the same person,
    so one résumé can never silently rename or overwrite someone else's profile.
    """
    qs = Candidate.objects.for_org(doc.org_id).exclude(status=Candidate.Status.PENDING_DELETION)
    if doc.candidate_id:
        found = qs.filter(pk=doc.candidate_id).first()
        if found:
            return found, "same_document", []
    name = (profile["contact"].get("name") or "").strip()
    conflicts: list[Conflict] = []

    def pick(matches: Any, how: str) -> Candidate | None:
        for cand in matches:
            if _names_differ(name, cand.full_name):
                if all(cand.pk != c.pk for c, _ in conflicts):
                    conflicts.append((cand, how))
            else:
                return cand
        return None

    email_hashes = [crypto.blind_index(e) for e in profile["contact"]["emails"]]
    if email_hashes:
        found = pick(qs.filter(email_hashes__overlap=email_hashes)[:20], "email")
        if found:
            return found, "email", conflicts
    phone_hashes = [crypto.blind_index(p) for p in profile["contact"]["phones"]]
    if phone_hashes:
        found = pick(qs.filter(phone_hashes__overlap=phone_hashes)[:20], "phone")
        if found:
            return found, "phone", conflicts
    # Near-duplicate text: SimHash prefilter, then a fuzzy ratio to confirm.
    mine = ExtractedText.objects.for_org(doc.org_id).filter(document=doc).first()
    if mine is not None:
        others = (
            ExtractedText.objects.for_org(doc.org_id)
            .exclude(document=doc)
            .filter(document__candidate__isnull=False)
            .values_list("simhash", "document_id", "document__candidate_id")
        )
        for sh, other_doc_id, cand_id in others:
            if hamming(sh, mine.simhash) <= SIMHASH_PREFILTER_DISTANCE:
                other = ExtractedText.objects.for_org(doc.org_id).get(document_id=other_doc_id)
                if fuzz.ratio(mine.text, other.text) >= NEAR_DUP_RATIO:
                    found = pick(qs.filter(pk=cand_id), "near_duplicate_text")
                    if found:
                        return found, "near_duplicate_text", conflicts
    return None, "", conflicts


def _check_suppression(doc: Document, profile: dict[str, Any]) -> None:
    hashes = [crypto.blind_index(e) for e in profile["contact"]["emails"]] + [
        crypto.blind_index(p) for p in profile["contact"]["phones"]
    ]
    if (
        hashes
        and SuppressionEntry.objects.filter(org_id=doc.org_id, value_hash__in=hashes).exists()
    ):
        raise PermanentError(ErrorCode.SUPPRESSED)


def _apply_scalars(c: Candidate, profile: dict[str, Any], doc: Document) -> None:
    contact = profile["contact"]
    values = {
        "full_name": contact["name"] or "",
        "headline": profile.get("headline") or "",
        "summary": profile.get("summary") or "",
        "current_title": profile.get("current_title") or "",
        "location_city": contact.get("city") or "",
        "location_country": contact.get("country") or "",
    }
    for field, value in values.items():
        if field not in c.edited_fields and (value or not getattr(c, field)):
            setattr(c, field, value[:300] if isinstance(value, str) else value)
    existing_emails = set(c.email_hashes)
    for email in contact["emails"]:
        h = crypto.blind_index(email)
        if h not in existing_emails:
            c.email_hashes.append(h)
            c.email_ciphertexts.append(crypto.encrypt_field(email.lower()))
            existing_emails.add(h)
    existing_phones = set(c.phone_hashes)
    for phone in contact["phones"]:
        h = crypto.blind_index(phone)
        if h not in existing_phones:
            c.phone_hashes.append(h)
            c.phone_ciphertexts.append(crypto.encrypt_field(phone))
            existing_phones.add(h)
    c.links = list(dict.fromkeys(c.links + contact.get("links", [])))[:10]
    c.languages = list(dict.fromkeys(c.languages + profile.get("languages", [])))[:10]
    c.total_experience_months = profile["total_experience_months"]
    levels = ["high_school", "diploma", "associate", "bachelor", "master", "doctorate"]
    found = [e["degree_level"] for e in profile["education"] if e["degree_level"] in levels]
    c.highest_degree_level = max(found, key=levels.index) if found else ""
    c.parse_confidence = profile.get("confidence", 0)
    c.parser = profile.get("parser", "")
    c.legal_basis = c.legal_basis or doc.legal_basis
    c.legal_basis_evidence = c.legal_basis_evidence or f"document:{doc.pk}:{doc.source}"
    c.last_activity_at = timezone.now()
    c.retention_until = _retention_until(doc.org)
    c.retention_warning_sent_at = None


def _replace_parsed_children(c: Candidate, profile: dict[str, Any], doc: Document) -> None:
    org_id = c.org_id
    dismissed = set(c.dismissed)
    for model in (Experience, Education, CandidateSkill, Certification):
        model.objects.for_org(org_id).filter(candidate=c, source=Source.PARSED).delete()
    edited = {
        r.fingerprint()
        for model in (Experience, Education, CandidateSkill, Certification)
        for r in model.objects.for_org(org_id).filter(candidate=c, source=Source.EDITED)
    }
    skip = dismissed | edited
    base = {"org_id": org_id, "candidate": c, "document": doc, "source": Source.PARSED}

    exps = []
    for e in profile["experiences"]:
        obj = Experience(
            **base,
            title=e["title"],
            normalized_title=e["normalized_title"],
            seniority=e["seniority"],
            company=e["company"],
            location=e["location"],
            start_year=(e["start"] or {}).get("year"),
            start_month=(e["start"] or {}).get("month"),
            end_year=(e["end"] or {}).get("year"),
            end_month=(e["end"] or {}).get("month"),
            is_current=e["is_current"],
            date_precision=e["date_precision"],
            months=e["months"],
            description=e["description"],
            ordinal=e["ordinal"],
            skill_ids=e["skill_ids"],
            flags=e["flags"],
            confidence=e["confidence"],
            evidence=e["evidence"],
        )
        if obj.fingerprint() not in skip:
            exps.append(obj)
    Experience.all_objects.bulk_create(exps)
    Education.all_objects.bulk_create(
        [
            o
            for o in (
                Education(
                    **base,
                    institution=e["institution"],
                    degree=e["degree"],
                    degree_level=e["degree_level"],
                    field=e["field"],
                    start_year=e["start_year"],
                    end_year=e["end_year"],
                    confidence=e["confidence"],
                    evidence=e["evidence"],
                )
                for e in profile["education"]
            )
            if o.fingerprint() not in skip
        ]
    )
    CandidateSkill.all_objects.bulk_create(
        [
            o
            for o in (
                CandidateSkill(
                    **base,
                    skill_id=s["skill_id"],
                    name=s["name"],
                    raw_text=s["raw_text"],
                    months=s["months"],
                    last_used_year=s["last_used_year"],
                    confidence=s["confidence"],
                    evidence=s["evidence"],
                )
                for s in profile["skills"]
            )
            if o.fingerprint() not in skip
        ]
    )
    Certification.all_objects.bulk_create(
        [
            o
            for o in (Certification(**base, name=name[:300]) for name in profile["certifications"])
            if o.fingerprint() not in skip
        ]
    )


def _suggest_merges(c: Candidate) -> bool:
    if not c.full_name:
        return False
    companies = set(
        Experience.objects.for_org(c.org_id).filter(candidate=c).values_list("company", flat=True)
    ) - {""}
    created = False
    others = Candidate.objects.for_org(c.org_id).exclude(pk=c.pk)
    if connection.vendor == "postgresql":
        candidates = others.filter(full_name__trigram_similar=c.full_name)[:20]
    else:  # no pg_trgm: prefilter on any name token; the fuzzy ratio below decides
        tokens = [t for t in re.findall(r"\w+", c.full_name) if len(t) > 1][:4]
        name_q = Q()
        for t in tokens:
            name_q |= Q(full_name__icontains=t)
        candidates = others.filter(name_q)[:200] if tokens else others.none()
    for other in candidates:
        score = fuzz.token_sort_ratio(c.full_name.lower(), other.full_name.lower())
        if score < NAME_MATCH_RATIO:
            continue
        shared = companies & set(
            Experience.objects.for_org(c.org_id)
            .filter(candidate=other)
            .values_list("company", flat=True)
        )
        if not shared:
            continue
        a, b = sorted([c, other], key=lambda x: str(x.pk))
        _, was_created = MergeSuggestion.all_objects.get_or_create(
            org_id=c.org_id,
            candidate_a=a,
            candidate_b=b,
            defaults={
                "reason": f"similar name, shared employer ({sorted(shared)[0]})",
                "score": score,
            },
        )
        created = created or was_created
    return created


def _suggest_conflicts(c: Candidate, conflicts: list[Conflict]) -> bool:
    """Open a merge suggestion for each profile that shares contact details or text with
    ``c`` but has a different name. Flags the other profile for review too."""
    labels = {"email": "email address", "phone": "phone number", "near_duplicate_text": "text"}
    created = False
    for other, how in conflicts:
        a, b = sorted([c, other], key=lambda x: str(x.pk))
        _, was_created = MergeSuggestion.all_objects.get_or_create(
            org_id=c.org_id,
            candidate_a=a,
            candidate_b=b,
            defaults={
                "reason": f"same {labels.get(how, how)}, different name",
                "score": float(fuzz.token_sort_ratio(c.full_name.lower(), other.full_name.lower())),
            },
        )
        if was_created:
            created = True
            reasons = sorted({*other.review_reasons, "possible_duplicate"})
            Candidate.objects.for_org(c.org_id).filter(pk=other.pk).update(
                needs_review=True, review_reasons=reasons
            )
    return created


def review_reasons(profile: dict[str, Any], doc: Document) -> list[str]:
    reasons = [f for f in profile["flags"] if f in REVIEW_FLAGS]
    if profile.get("parser") == "rules":
        reasons.append("rules_only_parse")
    if profile.get("confidence", 1) < LOW_CONFIDENCE:
        reasons.append("low_confidence")
    if doc.flags.get("low_text_density"):
        reasons.append("low_text_density")
    return sorted(set(reasons))


@transaction.atomic
def upsert_from_document(doc: Document) -> tuple[Candidate, bool]:
    """Create or update the candidate for ``doc``. Returns (candidate, needs_review)."""
    profile = current_profile(doc)
    if profile is None:
        raise PermanentError(ErrorCode.INTERNAL_ERROR, "no parse result")
    _check_suppression(doc, profile)
    existing, matched_by, conflicts = _find_existing(doc, profile)
    now = timezone.now()
    if existing is None:
        c = Candidate(
            org_id=doc.org_id,
            legal_basis=doc.legal_basis,
            last_activity_at=now,
            retention_until=_retention_until(doc.org),
        )
        action = "candidate.created"
    else:
        c = Candidate.objects.for_org(doc.org_id).select_for_update().get(pk=existing.pk)
        c.profile_version += 1
        action = "candidate.updated"
    _apply_scalars(c, profile, doc)
    reasons = review_reasons(profile, doc)
    if matched_by in {"email", "phone", "near_duplicate_text"}:
        reasons.append(f"linked_by_{matched_by}")
    c.flags = profile["flags"]
    c.save()
    _replace_parsed_children(c, profile, doc)
    Document.objects.for_org(doc.org_id).filter(pk=doc.pk).update(candidate=c)
    doc.candidate = c
    if _suggest_merges(c) | _suggest_conflicts(c, conflicts):
        reasons.append("possible_duplicate")
    # "linked_by_*" is informational; it does not by itself require review.
    blocking = [r for r in reasons if not r.startswith("linked_by_")]
    Candidate.objects.for_org(doc.org_id).filter(pk=c.pk).update(
        needs_review=bool(blocking) or (c.needs_review and existing is not None),
        review_reasons=sorted(set(reasons)),
    )
    c.refresh_from_db()
    record_event(
        org=doc.org_id,
        action=action,
        target=c,
        metadata={
            "document_id": str(doc.pk),
            "matched_by": matched_by,
            "name_conflicts": [str(o.pk) for o, _ in conflicts],
        },
    )
    from apps.search.services import enqueue_index

    enqueue_index(c)
    return c, bool(blocking)


# --- human edits ---------------------------------------------------------------------------------


def _log(c: Candidate, user: User, path: str, old: Any, new: Any, reason: str = "") -> None:
    CorrectionLog.all_objects.create(
        org_id=c.org_id,
        candidate=c,
        field_path=path,
        old_value=old,
        new_value=new,
        edited_by=user,
        reason=reason[:300],
        parser=c.parser,
    )
    record_event(
        org=c.org_id, actor=user, action="candidate.edited", target=c, metadata={"field": path}
    )


def _touch(c: Candidate) -> None:
    from apps.search.services import enqueue_index

    c.last_activity_at = timezone.now()
    c.retention_until = _retention_until(c.org)
    c.retention_warning_sent_at = None
    c.save(
        update_fields=[
            "last_activity_at",
            "retention_until",
            "retention_warning_sent_at",
            "edited_fields",
            "dismissed",
            "updated_at",
        ]
    )
    enqueue_index(c)


@transaction.atomic
def edit_field(c: Candidate, *, field: str, value: str, user: User, reason: str = "") -> None:
    if field not in EDITABLE_FIELDS:
        raise ValueError(f"{field} is not editable")
    old = getattr(c, field)
    if old == value:
        return
    setattr(c, field, value.strip()[:300])
    if field not in c.edited_fields:
        c.edited_fields.append(field)
    c.save(update_fields=[field, "updated_at"])
    _log(c, user, field, old, value, reason)
    _touch(c)


CHILD_MODELS = {
    "experience": Experience,
    "education": Education,
    "skill": CandidateSkill,
    "certification": Certification,
}
CHILD_FIELDS = {
    "experience": {
        "title",
        "company",
        "location",
        "start_year",
        "start_month",
        "end_year",
        "end_month",
        "is_current",
        "description",
    },
    "education": {"institution", "degree", "field", "start_year", "end_year", "degree_level"},
    "skill": {"name", "months", "last_used_year"},
    "certification": {"name"},
}


@transaction.atomic
def edit_child(c: Candidate, kind: str, record_id: Any, data: dict[str, Any], user: User) -> Any:
    model = CHILD_MODELS[kind]
    rec = model.objects.for_org(c.org_id).get(pk=record_id, candidate=c)
    old_fp = rec.fingerprint()
    changes = {}
    for k, v in data.items():
        if k in CHILD_FIELDS[kind] and getattr(rec, k) != v:
            changes[k] = (getattr(rec, k), v)
            setattr(rec, k, v)
    if not changes:
        return rec
    if kind == "skill":
        from apps.taxonomy.services import canonicalize

        rec.skill_id = canonicalize(rec.name)
    if kind == "experience":
        rec.months = _months(rec)
    rec.source = Source.EDITED
    rec.confidence = 1.0
    rec.save()
    if rec.fingerprint() != old_fp and old_fp not in c.dismissed:
        c.dismissed.append(old_fp)  # the parsed version must not come back on re-parse
    for k, (old, new) in changes.items():
        _log(c, user, f"{kind}.{k}", old, new)
    if kind == "experience":
        _recompute_experience(c)
    _touch(c)
    return rec


@transaction.atomic
def add_child(c: Candidate, kind: str, data: dict[str, Any], user: User) -> Any:
    model: Any = CHILD_MODELS[kind]
    fields = {k: v for k, v in data.items() if k in CHILD_FIELDS[kind]}
    rec = model(org_id=c.org_id, candidate=c, source=Source.EDITED, confidence=1.0, **fields)
    if kind == "skill":
        from apps.taxonomy.services import canonicalize

        rec.skill_id = canonicalize(rec.name)
    if kind == "experience":
        rec.months = _months(rec)
    rec.save()
    _log(c, user, f"{kind}.added", None, fields)
    if kind == "experience":
        _recompute_experience(c)
    _touch(c)
    return rec


@transaction.atomic
def delete_child(c: Candidate, kind: str, record_id: Any, user: User) -> None:
    rec = CHILD_MODELS[kind].objects.for_org(c.org_id).get(pk=record_id, candidate=c)
    fp = rec.fingerprint()
    if fp not in c.dismissed:
        c.dismissed.append(fp)
    _log(c, user, f"{kind}.deleted", {"fingerprint": fp}, None)
    rec.delete()
    if kind == "experience":
        _recompute_experience(c)
    _touch(c)


def _months(e: Experience) -> int | None:
    if not e.start_year:
        return None
    now = timezone.now()
    end_y = now.year if e.is_current else e.end_year
    end_m = now.month if e.is_current else (e.end_month or 12)
    if not end_y:
        return None
    months = (end_y * 12 + end_m) - (e.start_year * 12 + (e.start_month or 1)) + 1
    return months if months > 0 else None


def _recompute_experience(c: Candidate) -> None:
    from apps.parsing.dates import merged_months

    intervals = []
    now = timezone.now()
    for e in Experience.objects.for_org(c.org_id).filter(candidate=c):
        if e.start_year and (e.end_year or e.is_current):
            end_y = now.year if e.is_current else e.end_year
            end_m = now.month if e.is_current else (e.end_month or 12)
            intervals.append((e.start_year * 12 + (e.start_month or 1) - 1, end_y * 12 + end_m - 1))  # type: ignore[operator]
    Candidate.objects.for_org(c.org_id).filter(pk=c.pk).update(
        total_experience_months=merged_months(intervals)
    )
    c.refresh_from_db(fields=["total_experience_months"])


@transaction.atomic
def mark_reviewed(c: Candidate, user: User) -> None:
    Candidate.objects.for_org(c.org_id).filter(pk=c.pk).update(
        needs_review=False, review_reasons=[]
    )
    record_event(org=c.org_id, actor=user, action="candidate.reviewed", target=c)


def _clear_duplicate_flag(org_id: Any, *cands: Candidate) -> None:
    """Drop "possible_duplicate" from profiles that no longer have an open pair."""
    for c in cands:
        still_open = (
            MergeSuggestion.objects.for_org(org_id)
            .filter(status=MergeSuggestion.Status.OPEN)
            .filter(Q(candidate_a=c) | Q(candidate_b=c))
            .exists()
        )
        row = Candidate.objects.for_org(org_id).filter(pk=c.pk).first()
        if row is None or still_open or "possible_duplicate" not in row.review_reasons:
            continue
        reasons = [r for r in row.review_reasons if r != "possible_duplicate"]
        Candidate.objects.for_org(org_id).filter(pk=c.pk).update(
            review_reasons=reasons, needs_review=bool(reasons)
        )


def _move_job_history(org_id: Any, keep: Candidate, drop: Candidate) -> None:
    """Re-point ranking results and pipeline entries from ``drop`` to ``keep``.

    Where both profiles are in the same ranking run (or the same job's pipeline) the kept
    profile's row wins, except that a pipeline entry further along replaces an earlier one.
    """
    from apps.matching.models import MatchResult, PipelineEntry

    keep_runs = set(
        MatchResult.objects.for_org(org_id).filter(candidate=keep).values_list("run_id", flat=True)
    )
    for r in MatchResult.objects.for_org(org_id).filter(candidate=drop):
        if r.run_id in keep_runs:
            r.delete()
        else:
            r.candidate = keep
            r.save(update_fields=["candidate", "updated_at"])
    order = list(PipelineEntry.Stage.values)
    for e in PipelineEntry.objects.for_org(org_id).filter(candidate=drop):
        mine = PipelineEntry.objects.for_org(org_id).filter(candidate=keep, job=e.job_id).first()
        if mine is None:
            e.candidate = keep
            e.save(update_fields=["candidate", "updated_at"])
        elif order.index(e.stage) > order.index(mine.stage):
            mine.delete()
            e.candidate = keep
            e.save(update_fields=["candidate", "updated_at"])
        else:
            e.delete()


def _repoint_suggestions(org_id: Any, keep: Candidate, drop: Candidate) -> None:
    """Open pairs between ``drop`` and a third profile now concern ``keep`` instead."""
    pairs = (
        MergeSuggestion.objects.for_org(org_id)
        .filter(status=MergeSuggestion.Status.OPEN)
        .filter(Q(candidate_a=drop) | Q(candidate_b=drop))
    )
    for s in pairs:
        other = s.candidate_b if s.candidate_a_id == drop.pk else s.candidate_a
        if other.pk != keep.pk:
            a, b = sorted([keep, other], key=lambda x: str(x.pk))
            MergeSuggestion.all_objects.get_or_create(
                org_id=org_id,
                candidate_a=a,
                candidate_b=b,
                defaults={"reason": s.reason, "score": s.score},
            )
        s.delete()


def _merge_into(keep: Candidate, drop: Candidate, *, user: User) -> Candidate:
    org_id = keep.org_id
    keep = Candidate.objects.for_org(org_id).select_for_update().get(pk=keep.pk)
    drop = Candidate.objects.for_org(org_id).select_for_update().get(pk=drop.pk)
    for h, ct in zip(drop.email_hashes, drop.email_ciphertexts, strict=False):
        if h not in keep.email_hashes:
            keep.email_hashes.append(h)
            keep.email_ciphertexts.append(ct)
    for h, ct in zip(drop.phone_hashes, drop.phone_ciphertexts, strict=False):
        if h not in keep.phone_hashes:
            keep.phone_hashes.append(h)
            keep.phone_ciphertexts.append(ct)
    keep.links = list(dict.fromkeys(keep.links + drop.links))[:10]
    keep.languages = list(dict.fromkeys(keep.languages + drop.languages))[:10]
    # Empty fields on the kept profile are filled from the other one.
    for field in EDITABLE_FIELDS:
        if not getattr(keep, field) and getattr(drop, field):
            setattr(keep, field, getattr(drop, field))
    for model in (Experience, Education, CandidateSkill, Certification):
        have = {r.fingerprint() for r in model.objects.for_org(org_id).filter(candidate=keep)}
        for r in model.objects.for_org(org_id).filter(candidate=drop):
            if r.fingerprint() not in have:
                r.candidate = keep
                r.save(update_fields=["candidate", "updated_at"])
    CorrectionLog.objects.for_org(org_id).filter(candidate=drop).update(candidate=keep)
    Document.objects.for_org(org_id).filter(candidate=drop).update(candidate=keep)
    _move_job_history(org_id, keep, drop)
    _repoint_suggestions(org_id, keep, drop)
    keep.last_activity_at = timezone.now()
    keep.save()
    _recompute_experience(keep)
    record_event(
        org=org_id,
        actor=user,
        action="candidate.merged",
        target=keep,
        metadata={"merged_from": str(drop.pk)},
    )
    from apps.search.services import enqueue_delete, enqueue_index

    enqueue_delete(drop)
    drop.delete()
    _clear_duplicate_flag(org_id, keep)
    enqueue_index(keep)
    return keep


class MergeError(ValueError):
    pass


@transaction.atomic
def resolve_merge(
    s: MergeSuggestion, *, merge: bool, user: User, keep: Candidate | None = None
) -> Candidate | None:
    """Merge the pair into ``keep`` (one of the two; default ``candidate_a``), or dismiss it.

    The kept profile's human edits win; everything else (documents, contact details, records,
    ranking results, pipeline entries, history) moves over from the other profile.
    """
    s.status = MergeSuggestion.Status.MERGED if merge else MergeSuggestion.Status.DISMISSED
    s.resolved_by = user
    s.save(update_fields=["status", "resolved_by", "updated_at"])
    if not merge:
        record_event(org=s.org_id, actor=user, action="candidate.merge_dismissed", target=s)
        _clear_duplicate_flag(s.org_id, s.candidate_a, s.candidate_b)
        return None
    keep = keep or s.candidate_a
    if keep.pk not in (s.candidate_a_id, s.candidate_b_id):
        raise MergeError("The profile to keep must be one of the pair.")
    drop = s.candidate_b if keep.pk == s.candidate_a_id else s.candidate_a
    return _merge_into(keep, drop, user=user)


@transaction.atomic
def merge_candidates(keep: Candidate, drop: Candidate, *, user: User) -> Candidate:
    """Manual merge chosen by a human (no system suggestion needed)."""
    if keep.pk == drop.pk:
        raise MergeError("Pick a different profile to merge with.")
    if keep.org_id != drop.org_id:
        raise MergeError("Profiles belong to different organizations.")
    if Candidate.Status.PENDING_DELETION in (keep.status, drop.status):
        raise MergeError("A profile that is being deleted cannot be merged.")
    a, b = sorted([keep, drop], key=lambda x: str(x.pk))
    s, _ = MergeSuggestion.all_objects.get_or_create(
        org_id=keep.org_id,
        candidate_a=a,
        candidate_b=b,
        defaults={"reason": "manual merge", "score": 100.0},
    )
    s.status = MergeSuggestion.Status.MERGED
    s.resolved_by = user
    s.save(update_fields=["status", "resolved_by", "updated_at"])
    return _merge_into(keep, drop, user=user)
