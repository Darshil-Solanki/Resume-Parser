"""Turn audit events into plain-English rows for the audit log page.

The log stores only identifiers (who, what kind of thing, which id). This module looks the
names up when the page is shown, in bulk for one page of events, and writes each event as a
sentence ("owner@acme.example moved Alex Kim from Interviewing to Offer made for Senior Backend
Engineer"). Internal names (model labels, raw ids) never reach the page. Things that no longer
exist read as "an erased candidate", "a deleted job" and so on.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from apps.compliance.models import AuditEvent

# Filter categories on the audit page: label and the action prefixes they cover.
CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "signin": ("Sign-ins and security", ("auth.", "security.", "audit.", "account.")),
    "team": ("Team and organization", ("member.", "org.", "user.")),
    "candidates": ("Candidate profiles", ("candidate.",)),
    "documents": ("Résumé files and email intake", ("document.", "inbound.", "integration.")),
    "jobs": ("Jobs", ("job.",)),
    "ranking": ("AI ranking", ("match.",)),
    "pipeline": ("Hiring pipeline", ("pipeline.",)),
    "privacy": ("Privacy requests and retention", ("dsar.", "retention.")),
    "search": ("Searches", ("search.",)),
}

ROLE_LABELS = {
    "owner": "Owner",
    "admin": "Admin",
    "recruiter": "Recruiter",
    "hiring_manager": "Hiring manager",
    "auditor": "Auditor",
}
STAGE_LABELS = {
    "shortlisted": "Shortlisted",
    "interview": "Interviewing",
    "offer": "Offer made",
    "hired": "Hired",
    "rejected": "Rejected",
}


@dataclass
class Row:
    event: AuditEvent
    who: str
    text: str


class _Names:
    """Bulk name lookups for one page of events, scoped to the organization."""

    def __init__(self, org_id: Any, events: list[AuditEvent]) -> None:
        from apps.accounts.models import Membership, Organization, User
        from apps.candidates.models import Candidate, MergeSuggestion
        from apps.compliance.models import DataSubjectRequest
        from apps.documents.models import Document
        from apps.jobs.models import JobDescription
        from apps.matching.models import MatchResult, MatchRun, PipelineEntry

        def ids(target: str, *meta_keys: str) -> set[str]:
            out: set[str] = set()
            for e in events:
                if e.target_type == target and e.target_id:
                    out.add(e.target_id)
                for k in meta_keys:
                    v = (e.metadata or {}).get(k)
                    if isinstance(v, str) and v:
                        out.add(v)
                    elif isinstance(v, list):
                        out.update(x for x in v if isinstance(x, str))
            return out

        def rows(model: Any, wanted: set[str], **related: Any) -> dict[str, Any]:
            if not wanted:
                return {}
            qs = model._base_manager.filter(pk__in=_valid_uuids(wanted))
            if org_id and hasattr(model, "org_id"):
                qs = qs.filter(org_id=org_id)
            if related:
                qs = qs.select_related(*related["select"])
            return {str(o.pk): o for o in qs}

        self.memberships = rows(Membership, ids("accounts.membership"), select=["user"])
        user_ids = {e.actor_id for e in events if e.actor_type == "user" and e.actor_id}
        user_ids |= ids("accounts.user", "user_id", "owner_id")
        self.users = {
            str(u.pk): u.email for u in User.objects.filter(pk__in=_valid_uuids(user_ids))
        }
        self.orgs = {
            str(o.pk): o.name
            for o in Organization.objects.filter(pk__in=_valid_uuids(ids("accounts.organization")))
        }
        self.results = rows(MatchResult, ids("matching.matchresult"), select=["run__job"])
        self.runs = rows(MatchRun, ids("matching.matchrun"), select=["job"])
        self.entries = rows(PipelineEntry, ids("matching.pipelineentry"), select=["job"])
        self.merges = rows(MergeSuggestion, ids("candidates.mergesuggestion"))
        self.dsars = rows(DataSubjectRequest, ids("compliance.datasubjectrequest"))
        cand_ids = ids("candidates.candidate", "candidate_id", "merged_from", "name_conflicts")
        cand_ids |= {str(r.candidate_id) for r in self.results.values()}
        cand_ids |= {str(p.candidate_id) for p in self.entries.values()}
        cand_ids |= {str(d.candidate_id) for d in self.dsars.values() if d.candidate_id}
        for m in self.merges.values():
            cand_ids |= {str(m.candidate_a_id), str(m.candidate_b_id)}
        self.candidates = {
            k: (c.full_name or "an unnamed candidate") for k, c in rows(Candidate, cand_ids).items()
        }
        job_ids = ids("jobs.jobdescription", "job_id")
        self.jobs = {k: j.title for k, j in rows(JobDescription, job_ids).items()}
        self.documents = {
            k: d.original_filename for k, d in rows(Document, ids("documents.document")).items()
        }

    # -- labels ---------------------------------------------------------------------------
    def user(self, uid: Any) -> str:
        return self.users.get(str(uid or ""), "a removed user")

    def candidate(self, cid: Any) -> str:
        return self.candidates.get(str(cid or ""), "an erased candidate")

    def job(self, jid: Any) -> str:
        title = self.jobs.get(str(jid or ""))
        return f"“{title}”" if title else "a deleted job"


def _valid_uuids(values: Iterable[str]) -> list[str]:
    import uuid

    out = []
    for v in values:
        try:
            out.append(str(uuid.UUID(str(v))))
        except ValueError:
            continue
    return out


def _who(e: AuditEvent, n: _Names) -> str:
    if e.actor_type == AuditEvent.ActorType.SYSTEM:
        return "System"
    if e.actor_type == AuditEvent.ActorType.ANONYMOUS or not e.actor_id:
        return "Someone not signed in"
    return n.user(e.actor_id)


def _sentence(e: AuditEvent, n: _Names) -> str:
    m = e.metadata or {}
    tid = e.target_id

    def cand() -> str:
        return n.candidate(
            tid if e.target_type == "candidates.candidate" else m.get("candidate_id")
        )

    def job() -> str:
        return n.job(tid if e.target_type == "jobs.jobdescription" else m.get("job_id"))

    def doc() -> str:
        name = n.documents.get(tid)
        return f"the file “{name}”" if name else "a résumé file (since deleted)"

    def member() -> str:
        ms = n.memberships.get(tid)
        if ms:
            return ms.user.email
        return n.users.get(str(m.get("user_id") or ""), "a former member")

    def entry() -> tuple[str, str]:
        p = n.entries.get(tid)
        if p is not None:
            return n.candidate(p.candidate_id), n.job(p.job_id)
        return n.candidate(m.get("candidate_id")), n.job(m.get("job_id"))

    def result() -> tuple[str, str]:
        r = n.results.get(tid)
        if r is None:
            return "a candidate", "a deleted ranking"
        return n.candidate(r.candidate_id), n.job(r.run.job_id)

    def run_job() -> str:
        r = n.runs.get(tid)
        return n.job(r.job_id) if r else job()

    def dsar() -> str:
        d = n.dsars.get(tid)
        who = n.candidate(d.candidate_id if d else m.get("candidate_id"))
        return f"for {who}"

    def fields(key: str) -> str:
        vals = m.get(key) or []
        return ", ".join(str(v).replace("_", " ") for v in vals) or "settings"

    stage = STAGE_LABELS.get
    role = ROLE_LABELS.get
    texts: dict[str, Callable[[], str]] = {
        # sign-in and security
        "auth.login": lambda: "Signed in",
        "auth.logout": lambda: "Signed out",
        "auth.login_failed": lambda: "Failed sign-in attempt (wrong email or password)",
        "auth.mfa_added": lambda: "Set up two-factor authentication",
        "auth.mfa_removed": lambda: "Removed two-factor authentication",
        "account.blind_mode_changed": lambda: (
            "Turned blind review mode on" if m.get("on") else "Turned blind review mode off"
        ),
        "security.download_spike": lambda: (
            f"Unusually many résumé downloads ({m.get('downloads_this_hour', '?')} in an hour)"
        ),
        "audit.chain_verified": lambda: (
            f"Checked the audit log's integrity ({m.get('events', '?')} entries): "
            + ("intact" if m.get("ok") else "PROBLEM FOUND")
        ),
        # team and organization
        "org.created": lambda: (
            f"Created the organization {n.orgs.get(tid, '')}".rstrip()
            + (f" with owner {n.user(m.get('owner_id'))}" if m.get("owner_id") else "")
        ),
        "org.settings_changed": lambda: f"Changed organization settings ({fields('fields')})",
        "user.created_by_admin": lambda: f"Created an account for {n.user(tid)}",
        "member.added": lambda: f"Added {member()} as {role(m.get('role', ''), 'a member')}",
        "member.role_changed": lambda: (
            f"Changed {member()}'s role from {role(m.get('from', ''), '?')} "
            f"to {role(m.get('to', ''), '?')}"
        ),
        "member.removed": lambda: f"Removed {member()} from the organization",
        # candidates
        "candidate.created": lambda: f"Created the profile of {cand()} from an uploaded résumé",
        "candidate.updated": lambda: f"Updated the profile of {cand()} from a newer résumé",
        "candidate.edited": lambda: (
            f"Edited {cand()}'s profile ("
            + str(m.get("field") or "a field").replace("_", " ").replace(".", " ")
            + ")"
        ),
        "candidate.viewed": lambda: (
            f"Opened {cand()}'s profile"
            + (f" from the {n.job(m.get('job_id'))} pipeline" if m.get("via") == "pipeline" else "")
        ),
        "candidate.reviewed": lambda: f"Marked {cand()}'s profile as reviewed",
        "candidate.merged": lambda: (
            f"Merged {n.candidate(m.get('merged_from'))} into {cand()} (same person)"
        ),
        "candidate.merge_dismissed": lambda: _pair(n, tid),
        "candidate.erased": lambda: (
            f"Erased a candidate's data ({m.get('documents', 0)} file(s))"
            + (f": {str(m.get('reason')).replace('_', ' ')}" if m.get("reason") else "")
        ),
        # documents and intake
        "document.uploaded": lambda: (
            f"Uploaded {doc()}" + (" by email" if m.get("source") in {"email", "gmail"} else "")
        ),
        "document.downloaded": lambda: f"Downloaded {doc()}",
        "document.deleted": lambda: (
            f"Deleted {doc()}" if tid in n.documents else "Deleted a résumé file"
        ),
        "document.rejected": lambda: (
            f"Rejected {doc()}"
            + (f": {str(m.get('code') or m.get('reason')).replace('_', ' ')}" if m else "")
        ),
        "document.reprocess": lambda: f"Re-processed {doc()}",
        "inbound.quarantined": lambda: (
            f"Held an email from @{m.get('from_domain', '?')} for review: "
            f"{str(m.get('reason', '')).replace('_', ' ')}"
        ),
        "inbound.accepted": lambda: (
            f"Accepted an emailed résumé ({m.get('attachments', 0)} file(s))"
        ),
        "inbound.rejected": lambda: (
            f"Refused an email from @{m.get('from_domain', '?')}: "
            f"{str(m.get('reason', '')).replace('_', ' ')}"
        ),
        "integration.gmail_connected": lambda: "Connected a Gmail account",
        "integration.gmail_disconnected": lambda: "Disconnected a Gmail account",
        "integration.gmail_label_set": lambda: f"Chose the Gmail label “{m.get('label', '')}”",
        "integration.gmail_synced": lambda: (
            f"Fetched résumés from Gmail ({m.get('documents', 0)} file(s))"
        ),
        "integration.mailbox_saved": lambda: "Changed the email-forwarding settings",
        "integration.mailbox_rotated": lambda: "Issued a new email-forwarding address",
        # jobs
        "job.created": lambda: f"Created the job {job()}",
        "job.updated": lambda: f"Edited the job {job()} ({fields('fields')})",
        "job.requirements_suggested": lambda: (
            f"Suggested {m.get('count', 'some')} requirement(s) for {job()}"
        ),
        "job.requirement_saved": lambda: f"Saved a requirement on {job()}",
        "job.requirement_deleted": lambda: (
            f"Deleted the requirement “{m.get('value', '')}” from {job()}"
            if m.get("value")
            else f"Deleted a requirement from {job()}"
        ),
        "job.requirements_confirmed": lambda: (
            f"Confirmed {m.get('count', 'the')} requirement(s) on {job()}"
        ),
        "job.access_granted": lambda: (
            f"Assigned {n.user(m.get('user_id'))} as hiring manager on {job()}"
        ),
        "job.access_revoked": lambda: (
            f"Removed {n.user(m.get('user_id'))} as hiring manager from {job()}"
        ),
        # ranking
        "match.run_started": lambda: f"Started an AI ranking for {run_job()}",
        "match.result_viewed": lambda: "Opened the ranking explanation for {} on {}".format(
            *result()
        ),
        "match.feedback": lambda: "Gave ranking feedback “{}” on {} for {}".format(
            str(m.get("label", "")).replace("_", " "), *result()
        ),
        # pipeline
        "pipeline.added": lambda: "Shortlisted {} for {}".format(*entry()),
        "pipeline.stage_changed": lambda: "Moved {} from {} to {} for {}".format(
            entry()[0],
            stage(m.get("from", ""), "?"),
            stage(m.get("to", ""), "?"),
            entry()[1],
        ),
        "pipeline.commented": lambda: "Added a note on {} for {}".format(*entry()),
        "pipeline.removed": lambda: "Removed {} from the {} pipeline".format(*entry()),
        # privacy
        "dsar.lookup": lambda: (
            f"Looked up a person by email for a privacy request ({m.get('matches', 0)} match(es))"
        ),
        "dsar.access_opened": lambda: f"Opened a data access request {dsar()}",
        "dsar.access_exported": lambda: f"Exported all data held on {cand()}",
        "dsar.rectification_opened": lambda: f"Opened a correction request {dsar()}",
        "dsar.rectification_completed": lambda: f"Completed a correction request {dsar()}",
        "dsar.erasure_opened": lambda: f"Opened an erasure request {dsar()}",
        "dsar.erasure_completed": lambda: "Completed an erasure request (the data was deleted)",
        "dsar.erasure_failed": lambda: f"An erasure request failed {dsar()}",
        "retention.warning": lambda: (
            f"{m.get('count', 'Some')} profile(s) reach the end of the retention period soon"
        ),
        # search
        "search.performed": lambda: (
            f"Searched candidates for “{m.get('q')}” ({m.get('results', 0)} result(s))"
            if m.get("q")
            else f"Filtered candidates ({m.get('results', 0)} result(s))"
        ),
    }
    fn = texts.get(e.action)
    if fn is not None:
        return fn()
    area, _, verb = e.action.partition(".")
    return f"{area.replace('_', ' ').capitalize()}: {verb.replace('_', ' ') or 'event'}"


def _pair(n: _Names, tid: str) -> str:
    s = n.merges.get(tid)
    if s is None:
        return "Marked two possible duplicates as different people"
    a, b = n.candidate(s.candidate_a_id), n.candidate(s.candidate_b_id)
    return f"Marked {a} and {b} as different people (not duplicates)"


def describe(org_id: Any, events: Iterable[AuditEvent]) -> list[Row]:
    events = list(events)
    names = _Names(org_id, events)
    return [Row(event=e, who=_who(e, names), text=_sentence(e, names)) for e in events]
