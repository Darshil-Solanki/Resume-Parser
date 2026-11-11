"""Hiring pipeline pages: shortlist candidates for a job and move them through the stages.

Hiring managers work only on jobs they are assigned to; for candidates in those jobs'
pipelines they see the full (read-only) profile, so they can interview and decide.
"""

from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import Action, can
from apps.candidates import selectors as candidate_selectors
from apps.candidates.models import Candidate
from apps.compliance.services import record_event
from apps.core.types import OrgRequest
from apps.jobs import services as job_services
from apps.matching import pipeline
from apps.matching.models import MatchResult, PipelineEntry
from apps.web.decorators import org_required


def _visible_job(request: OrgRequest, job_id: Any) -> Any:
    try:
        job = (
            job_services.visible_jobs(request.organization, request.user, request.membership)
            .filter(pk=job_id)
            .first()
        )
    except (ValueError, ValidationError):
        job = None
    if job is None:
        raise Http404
    return job


def _entry(request: OrgRequest, entry_id: Any) -> PipelineEntry:
    entry = get_object_or_404(
        PipelineEntry.objects.for_org(request.organization).select_related("job", "candidate"),
        pk=entry_id,
    )
    _visible_job(request, entry.job_id)  # hiring managers: only assigned jobs
    return entry


@org_required(Action.PIPELINE_MANAGE)
@require_POST
def pipeline_add(request: OrgRequest) -> HttpResponse:
    """Shortlist from a ranking result (anyone on the job) or from a profile (staff)."""
    result = None
    result_id = request.POST.get("result")
    if result_id:
        try:
            result = (
                MatchResult.objects.for_org(request.organization)
                .select_related("run", "candidate")
                .filter(pk=result_id)
                .first()
            )
        except (ValueError, ValidationError):
            result = None
        if result is None:
            raise Http404
        job = _visible_job(request, result.run.job_id)
        candidate = result.candidate
    else:
        if not can(request.membership, Action.CANDIDATE_VIEW):
            raise Http404
        job = _visible_job(request, request.POST.get("job"))
        try:
            candidate = (
                Candidate.objects.for_org(request.organization)
                .filter(pk=request.POST.get("candidate"))
                .first()
            )
        except (ValueError, ValidationError):
            candidate = None
        if candidate is None:
            raise Http404
    try:
        entry, created = pipeline.add_to_pipeline(
            job, candidate, user=request.user, result=result, note=request.POST.get("note", "")
        )
    except pipeline.PipelineError as exc:
        messages.error(request, str(exc))
        if result is not None:
            return redirect("web:result_detail", result_id=result.pk)
        return redirect("web:candidate_detail", candidate_id=candidate.pk)
    messages.success(
        request,
        f"Shortlisted for {job.title}." if created else f"Already in the {job.title} pipeline.",
    )
    return redirect("web:pipeline_entry", entry_id=entry.pk)


@org_required(Action.PIPELINE_MANAGE)
def pipeline_entry(request: OrgRequest, entry_id: str) -> HttpResponse:
    entry = _entry(request, entry_id)
    c = candidate_selectors.candidate_detail(request.organization, entry.candidate_id)
    if c is None:
        raise Http404
    record_event(
        org=request.organization,
        actor=request.user,
        action="candidate.viewed",
        target=c,
        request=request,
        metadata={"via": "pipeline", "job_id": str(entry.job_id)},
    )
    return render(
        request,
        "web/jobs/pipeline_entry.html",
        {
            "entry": entry,
            "c": c,
            "sources": candidate_selectors.candidate_sources(c),
            "events": entry.events.select_related("user")[:100],
            "moves": [
                (v, PipelineEntry.Stage(v).label) for v in pipeline.allowed_moves(entry.stage)
            ],
            "final": entry.stage in pipeline.FINAL_STAGES,
            "blind": False,
        },
    )


@org_required(Action.PIPELINE_MANAGE)
@require_POST
def pipeline_move(request: OrgRequest, entry_id: str) -> HttpResponse:
    entry = _entry(request, entry_id)
    try:
        if request.POST.get("stage"):
            pipeline.move_stage(
                entry,
                stage=request.POST["stage"],
                user=request.user,
                note=request.POST.get("note", ""),
            )
            messages.success(request, f"Moved to “{entry.get_stage_display()}”.")
        else:
            pipeline.add_comment(entry, user=request.user, note=request.POST.get("note", ""))
            messages.success(request, "Comment added.")
    except pipeline.PipelineError as exc:
        messages.error(request, str(exc))
    if request.POST.get("back") == "job":
        return redirect("web:job_detail", job_id=entry.job_id)
    return redirect("web:pipeline_entry", entry_id=entry.pk)


@org_required(Action.JOB_MANAGE)
@require_POST
def pipeline_remove(request: OrgRequest, entry_id: str) -> HttpResponse:
    entry = _entry(request, entry_id)
    job_id = entry.job_id
    pipeline.remove_from_pipeline(entry, user=request.user)
    messages.success(request, "Removed from the pipeline.")
    return redirect("web:job_detail", job_id=job_id)
