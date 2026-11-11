"""Hiring pipeline: shortlist → interview → offer → hired, or rejected (with a reason).

Recruiters and admins work on every job; hiring managers only on jobs they are assigned to
(the views scope jobs with ``visible_jobs``). Every change is kept as a ``PipelineEvent`` and an
audit event.
"""

from typing import Any

from django.db import transaction

from apps.accounts.models import User
from apps.candidates.models import Candidate
from apps.compliance.services import record_event
from apps.jobs.models import JobDescription
from apps.matching.models import MatchFeedback, MatchResult, PipelineEntry, PipelineEvent

Stage = PipelineEntry.Stage
# Stages that end the process for this job: no further stage changes (comments still allowed).
FINAL_STAGES = {Stage.HIRED, Stage.REJECTED}
# The forward order. A candidate can skip ahead but never move back; "rejected" is allowed from
# any stage that is not final.
FORWARD = [Stage.SHORTLISTED, Stage.INTERVIEW, Stage.OFFER, Stage.HIRED]


def allowed_moves(current: str) -> list[str]:
    """Stages an entry at ``current`` may move to."""
    if current in FINAL_STAGES:
        return []
    later = FORWARD[FORWARD.index(Stage(current)) + 1 :]
    return [*later, Stage.REJECTED]


class PipelineError(ValueError):
    pass


@transaction.atomic
def add_to_pipeline(
    job: JobDescription,
    candidate: Candidate,
    *,
    user: User,
    result: MatchResult | None = None,
    note: str = "",
) -> tuple[PipelineEntry, bool]:
    """Shortlist ``candidate`` for ``job``. Returns (entry, created)."""
    if candidate.org_id != job.org_id or (result is not None and result.org_id != job.org_id):
        raise PipelineError("Candidate and job belong to different organizations.")
    if job.status == JobDescription.Status.CLOSED:
        raise PipelineError("This job is closed. Reopen it to shortlist candidates.")
    if candidate.status != Candidate.Status.ACTIVE:
        raise PipelineError("This candidate is being deleted and cannot be shortlisted.")
    entry, created = PipelineEntry.all_objects.get_or_create(
        org_id=job.org_id,
        job=job,
        candidate=candidate,
        defaults={"result": result, "added_by": user, "updated_by": user},
    )
    if not created:
        return entry, False
    PipelineEvent.all_objects.create(
        org_id=job.org_id, entry=entry, to_stage=entry.stage, note=note[:1000], user=user
    )
    if result is not None:  # also counts as ranking feedback for the AI evaluation page
        MatchFeedback.all_objects.create(
            org_id=job.org_id, result=result, user=user, label=MatchFeedback.Label.SHORTLISTED
        )
    record_event(
        org=job.org_id,
        actor=user,
        action="pipeline.added",
        target=entry,
        metadata={"job_id": str(job.pk), "candidate_id": str(candidate.pk)},
    )
    return entry, True


@transaction.atomic
def move_stage(entry: PipelineEntry, *, stage: str, user: User, note: str = "") -> PipelineEntry:
    note = note.strip()[:1000]
    if stage not in Stage.values:
        raise PipelineError("Unknown stage.")
    if stage == entry.stage:
        if not note:
            raise PipelineError("Nothing changed. Pick a different stage or add a comment.")
        return add_comment(entry, user=user, note=note)
    if entry.stage in FINAL_STAGES:
        raise PipelineError(
            f"This candidate is already {entry.get_stage_display().lower()}; the decision is "
            "final. You can still add a comment."
        )
    if stage not in allowed_moves(entry.stage):
        raise PipelineError(
            f"A candidate cannot move back from “{entry.get_stage_display()}” to "
            f"“{Stage(stage).label}”."
        )
    if stage == Stage.REJECTED and not note:
        raise PipelineError("Give a short reason when rejecting a candidate.")
    old = entry.stage
    entry.stage = stage
    entry.updated_by = user
    entry.save(update_fields=["stage", "updated_by", "updated_at"])
    PipelineEvent.all_objects.create(
        org_id=entry.org_id, entry=entry, from_stage=old, to_stage=stage, note=note, user=user
    )
    record_event(
        org=entry.org_id,
        actor=user,
        action="pipeline.stage_changed",
        target=entry,
        metadata={"from": old, "to": stage, "job_id": str(entry.job_id)},
    )
    return entry


@transaction.atomic
def add_comment(entry: PipelineEntry, *, user: User, note: str) -> PipelineEntry:
    note = note.strip()[:1000]
    if not note:
        raise PipelineError("The comment is empty.")
    PipelineEvent.all_objects.create(org_id=entry.org_id, entry=entry, note=note, user=user)
    entry.updated_by = user
    entry.save(update_fields=["updated_by", "updated_at"])
    record_event(
        org=entry.org_id, actor=user, action="pipeline.commented", target=entry, metadata={}
    )
    return entry


@transaction.atomic
def remove_from_pipeline(entry: PipelineEntry, *, user: User) -> None:
    record_event(
        org=entry.org_id,
        actor=user,
        action="pipeline.removed",
        target=entry,
        metadata={"job_id": str(entry.job_id), "candidate_id": str(entry.candidate_id)},
    )
    entry.delete()


def stage_counts(entries: Any) -> dict[str, int]:
    counts = {s: 0 for s in Stage.values}
    for stage in entries.values_list("stage", flat=True):
        counts[stage] += 1
    return counts
