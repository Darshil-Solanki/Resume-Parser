from typing import Any

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.models import Membership, Role
from apps.accounts.permissions import Action, can
from apps.compliance.services import record_event
from apps.core.types import OrgRequest
from apps.jobs import services as job_services
from apps.jobs.models import JobAccess, JobDescription, JobRequirement
from apps.matching import pipeline
from apps.matching import services as match_services
from apps.matching.models import MatchFeedback, MatchResult, MatchRun, PipelineEntry
from apps.web.decorators import org_required
from apps.web.forms import JobForm, MatchRunForm, RequirementForm


def _job(request: OrgRequest, job_id: Any) -> JobDescription:
    job = (
        job_services.visible_jobs(request.organization, request.user, request.membership)
        .filter(pk=job_id)
        .first()
    )
    if job is None:
        raise Http404
    return job


def _manageable_job(request: OrgRequest, job_id: Any) -> JobDescription:
    job = _job(request, job_id)
    if not can(request.membership, Action.JOB_MANAGE):
        raise Http404
    return job


@org_required(Action.JOB_VIEW_ASSIGNED)
def job_list(request: OrgRequest) -> HttpResponse:
    jobs = job_services.visible_jobs(request.organization, request.user, request.membership)
    return render(request, "web/jobs/list.html", {"jobs": jobs})


@org_required(Action.JOB_MANAGE)
@require_http_methods(["GET", "POST"])
def job_create(request: OrgRequest) -> HttpResponse:
    form = JobForm(request.POST or None, creating=True)
    if request.method == "POST" and form.is_valid():
        job = job_services.create_job(
            org=request.organization, user=request.user, **form.cleaned_data
        )
        job_services.suggest_requirements(job, actor=request.user)
        messages.info(
            request,
            "Requirements were suggested from the description. Review and "
            "confirm them before running a match.",
        )
        return redirect("web:job_detail", job_id=job.pk)
    return render(request, "web/jobs/form.html", {"form": form})


@org_required(Action.JOB_MANAGE)
@require_http_methods(["GET", "POST"])
def job_edit(request: OrgRequest, job_id: str) -> HttpResponse:
    job = _manageable_job(request, job_id)
    initial = {f: getattr(job, f) for f in job_services.JOB_EDITABLE_FIELDS}
    form = JobForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        job_services.update_job(job, user=request.user, **form.cleaned_data)
        messages.success(request, "Job saved.")
        return redirect("web:job_detail", job_id=job.pk)
    return render(request, "web/jobs/form.html", {"form": form, "job": job})


@org_required(Action.JOB_VIEW_ASSIGNED)
def job_detail(request: OrgRequest, job_id: str) -> HttpResponse:
    job = _job(request, job_id)
    reqs = JobRequirement.objects.for_org(request.organization).filter(job=job)
    hms = Membership.objects.filter(
        org=request.organization, role=Role.HIRING_MANAGER
    ).select_related("user")
    entries = (
        PipelineEntry.objects.for_org(request.organization)
        .filter(job=job)
        .select_related("candidate", "updated_by")
    )
    stage_filter = request.GET.get("stage", "")
    if stage_filter not in PipelineEntry.Stage.values:
        stage_filter = ""
    return render(
        request,
        "web/jobs/detail.html",
        {
            "job": job,
            "requirements": reqs,
            "unconfirmed": reqs.filter(confirmed=False).count(),
            "runs": MatchRun.objects.for_org(request.organization).filter(job=job)[:10],
            "req_form": RequirementForm(),
            "run_form": MatchRunForm(),
            "kinds": JobRequirement.Kind.choices,
            "importances": JobRequirement.Importance.choices,
            "hiring_managers": hms,
            "pipeline": entries.filter(stage=stage_filter) if stage_filter else entries,
            "pipeline_total": entries.count(),
            "stage_counts": pipeline.stage_counts(entries),
            "stage_filter": stage_filter,
            "stages": PipelineEntry.Stage.choices,
            "access": set(
                JobAccess.objects.for_org(request.organization)
                .filter(job=job)
                .values_list("user_id", flat=True)
            ),
            "hiring_team": [
                a.user
                for a in JobAccess.objects.for_org(request.organization)
                .filter(job=job)
                .select_related("user")
            ],
        },
    )


@org_required(Action.JOB_MANAGE)
@require_POST
def job_suggest(request: OrgRequest, job_id: str) -> HttpResponse:
    job = _manageable_job(request, job_id)
    created = job_services.suggest_requirements(job, actor=request.user)
    messages.info(request, f"{len(created)} requirement(s) suggested. Confirm before matching.")
    return redirect("web:job_detail", job_id=job.pk)


@org_required(Action.JOB_MANAGE)
@require_POST
def requirement_save(
    request: OrgRequest, job_id: str, requirement_id: str | None = None
) -> HttpResponse:
    job = _manageable_job(request, job_id)
    req = None
    if requirement_id:
        req = get_object_or_404(
            JobRequirement.objects.for_org(request.organization), pk=requirement_id, job=job
        )
    form = RequirementForm(request.POST)
    if not form.is_valid():
        messages.error(request, "; ".join(f"{k}: {v[0]}" for k, v in form.errors.items()))
    else:
        try:
            job_services.save_requirement(
                job, user=request.user, data=form.cleaned_data, requirement=req
            )
        except ValueError as exc:
            messages.error(request, str(exc))
    return redirect("web:job_detail", job_id=job.pk)


@org_required(Action.JOB_MANAGE)
@require_POST
def requirement_delete(request: OrgRequest, job_id: str, requirement_id: str) -> HttpResponse:
    job = _manageable_job(request, job_id)
    req = get_object_or_404(
        JobRequirement.objects.for_org(request.organization), pk=requirement_id, job=job
    )
    record_event(
        org=request.organization,
        actor=request.user,
        action="job.requirement_deleted",
        target=job,
        metadata={"requirement_id": str(req.pk), "kind": req.kind, "value": req.value[:200]},
    )
    req.delete()
    return redirect("web:job_detail", job_id=job.pk)


@org_required(Action.JOB_MANAGE)
@require_POST
def requirements_confirm(request: OrgRequest, job_id: str) -> HttpResponse:
    job = _manageable_job(request, job_id)
    n = job_services.confirm_all(job, request.user)
    messages.success(request, f"Confirmed {n} requirement(s).")
    return redirect("web:job_detail", job_id=job.pk)


@org_required(Action.JOB_MANAGE)
@require_POST
def job_access(request: OrgRequest, job_id: str) -> HttpResponse:
    job = _manageable_job(request, job_id)
    member = get_object_or_404(
        Membership,
        org=request.organization,
        user_id=request.POST.get("user_id"),
        role=Role.HIRING_MANAGER,
    )
    existing = JobAccess.objects.for_org(request.organization).filter(job=job, user=member.user)
    if existing.exists():
        existing.delete()
        action = "job.access_revoked"
        messages.success(request, f"{member.user.email} no longer works on this job.")
    else:
        JobAccess.all_objects.create(org=request.organization, job=job, user=member.user)
        action = "job.access_granted"
        messages.success(request, f"{member.user.email} is now on this job's hiring team.")
    record_event(
        org=request.organization,
        actor=request.user,
        action=action,
        target=job,
        metadata={"user_id": str(member.user_id)},
    )
    return redirect("web:job_detail", job_id=job.pk)


@org_required(Action.MATCH_RUN)
@require_POST
def run_create(request: OrgRequest, job_id: str) -> HttpResponse:
    job = _manageable_job(request, job_id)
    form = MatchRunForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Invalid match settings.")
        return redirect("web:job_detail", job_id=job.pk)
    d = form.cleaned_data
    try:
        run = match_services.start_run(
            job,
            user=request.user,
            must_have_mode=d["must_have_mode"],
            shortlist_size=d["shortlist_size"],
            use_ai=d["use_ai"],
            stability_check=d["stability_check"],
            weights={
                k: d[f"w_{k}"]
                for k in ("requirements", "experience", "semantic", "title")
                if d.get(f"w_{k}") is not None
            },
        )
    except match_services.MatchError as exc:
        messages.error(request, str(exc))
        return redirect("web:job_detail", job_id=job.pk)
    return redirect("web:run_detail", run_id=run.pk)


def _run(request: OrgRequest, run_id: Any) -> MatchRun:
    run = get_object_or_404(
        MatchRun.objects.for_org(request.organization).select_related("job"), pk=run_id
    )
    _job(request, run.job_id)  # hiring managers: only assigned jobs
    return run


@org_required(Action.JOB_VIEW_ASSIGNED)
def run_detail(request: OrgRequest, run_id: str) -> HttpResponse:
    run = _run(request, run_id)
    hm = request.membership.role == Role.HIRING_MANAGER
    blind = request.user.blind_mode or hm  # hiring managers always see blinded results
    all_results = MatchResult.objects.for_org(request.organization).filter(run=run)
    # The list shows the shortlist (the top N the recruiter asked for); the rest of the
    # retrieved candidates are one click away, never mixed in silently.
    shortlist_size = int(run.params.get("shortlist_size") or settings.MATCH_AI_SHORTLIST)
    show_all = request.GET.get("all") == "1"
    results = all_results.select_related("candidate")
    ctx = {
        "run": run,
        # A run keeps a bounded set (retrieval is capped by SEARCH_LEG_LIMIT), so "all" is all.
        "results": results if show_all else results[:shortlist_size],
        "shortlist_size": shortlist_size,
        "result_total": all_results.count(),
        "show_all": show_all,
        "in_pipeline": {
            e.candidate_id: e
            for e in PipelineEntry.objects.for_org(request.organization).filter(job=run.job_id)
        },
        "blind": blind,
        "forced_blind": hm,
        "polling": run.status in {MatchRun.Status.QUEUED, MatchRun.Status.RUNNING},
    }
    template = "web/jobs/partials/run_results.html" if request.htmx else "web/jobs/run.html"
    return render(request, template, ctx)


@org_required(Action.JOB_VIEW_ASSIGNED)
def result_detail(request: OrgRequest, result_id: str) -> HttpResponse:
    result = get_object_or_404(
        MatchResult.objects.for_org(request.organization).select_related(
            "run", "run__job", "candidate"
        ),
        pk=result_id,
    )
    _job(request, result.run.job_id)
    hm = request.membership.role == Role.HIRING_MANAGER
    blind = request.user.blind_mode or hm
    record_event(
        org=request.organization, actor=request.user, action="match.result_viewed", target=result
    )
    reqs = {r["id"]: r for r in result.run.requirements_snapshot}
    baseline = {r["requirement_id"]: r for r in result.baseline_explanation.get("requirements", [])}
    ai = {
        r["requirement_id"]: r for r in (result.ai_output_validated or {}).get("requirements", [])
    }
    rows = [{"req": reqs[rid], "ai": ai.get(rid), "baseline": baseline.get(rid)} for rid in reqs]
    return render(
        request,
        "web/jobs/result.html",
        {
            "r": result,
            "run": result.run,
            "rows": rows,
            "blind": blind,
            "forced_blind": hm,
            "feedback": MatchFeedback.objects.for_org(request.organization)
            .filter(result=result)
            .select_related("user"),
            "labels": [
                (v, label)
                for v, label in MatchFeedback.Label.choices
                if v != MatchFeedback.Label.SHORTLISTED  # shortlisting is the pipeline button
            ],
            "entry": PipelineEntry.objects.for_org(request.organization)
            .filter(job=result.run.job_id, candidate=result.candidate_id)
            .first(),
        },
    )


@org_required(Action.MATCH_FEEDBACK)
@require_POST
def result_feedback(request: OrgRequest, result_id: str) -> HttpResponse:
    result = get_object_or_404(
        MatchResult.objects.for_org(request.organization).select_related("run"), pk=result_id
    )
    _job(request, result.run.job_id)
    try:
        match_services.record_feedback(
            result,
            user=request.user,
            label=request.POST.get("label", ""),
            note=request.POST.get("note", ""),
        )
        messages.success(request, "Feedback recorded.")
    except match_services.MatchError as exc:
        messages.error(request, str(exc))
    return redirect("web:result_detail", result_id=result.pk)


@org_required(Action.MATCH_RUN)
@require_POST
def run_resume(request: OrgRequest, run_id: str) -> HttpResponse:
    run = _run(request, run_id)
    match_services.resume_ai(run)
    return redirect("web:run_detail", run_id=run.pk)
