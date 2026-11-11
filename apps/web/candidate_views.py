from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.permissions import Action
from apps.candidates import selectors, services
from apps.candidates.models import Candidate, MergeSuggestion
from apps.compliance.services import record_event
from apps.core.types import OrgRequest
from apps.web.decorators import org_required
from apps.web.forms import (
    CandidateFieldsForm,
    CertificationForm,
    EducationForm,
    ExperienceForm,
    SkillForm,
)

CHILD_FORMS = {
    "experience": ExperienceForm,
    "education": EducationForm,
    "skill": SkillForm,
    "certification": CertificationForm,
}


def _candidate(request: OrgRequest, candidate_id: Any) -> Candidate:
    c = selectors.candidate_detail(request.organization, candidate_id)
    if c is None:
        raise Http404
    return c


def _detail_context(request: OrgRequest, c: Candidate) -> dict[str, Any]:
    from apps.jobs.models import JobDescription
    from apps.matching.models import PipelineEntry

    org = request.organization
    in_pipeline = PipelineEntry.objects.for_org(org).filter(candidate=c).select_related("job")
    return {
        "c": c,
        "sources": selectors.candidate_sources(c),
        "history": selectors.candidate_history(c),
        "fields_form": CandidateFieldsForm(
            initial={f: getattr(c, f) for f in services.EDITABLE_FIELDS}
        ),
        "blind": request.user.blind_mode,
        "merges": selectors.open_merge_suggestions(org).filter(Q(candidate_a=c) | Q(candidate_b=c)),
        "pipeline": in_pipeline,
        "shortlist_jobs": JobDescription.objects.for_org(org)
        .filter(status=JobDescription.Status.OPEN)
        .exclude(pk__in=in_pipeline.values("job_id"))
        .order_by("title"),
        "queue_left": selectors.review_queue(org).count()
        if request.GET.get("queue") == "1"
        else None,
    }


@org_required(Action.CANDIDATE_VIEW)
def candidate_detail(request: OrgRequest, candidate_id: str) -> HttpResponse:
    c = _candidate(request, candidate_id)
    record_event(
        org=request.organization,
        actor=request.user,
        action="candidate.viewed",
        target=c,
        request=request,
    )
    return render(request, "web/candidates/detail.html", _detail_context(request, c))


@org_required(Action.CANDIDATE_EDIT)
@require_POST
def candidate_edit_fields(request: OrgRequest, candidate_id: str) -> HttpResponse:
    c = _candidate(request, candidate_id)
    form = CandidateFieldsForm(request.POST)
    if form.is_valid():
        for field, value in form.cleaned_data.items():
            if (
                field in request.POST
                and field in services.EDITABLE_FIELDS
                and value != getattr(c, field)
            ):
                services.edit_field(c, field=field, value=value or "", user=request.user)
        messages.success(request, "Profile updated.")
    else:
        messages.error(request, "Could not save the profile.")
    return redirect("web:candidate_detail", candidate_id=c.pk)


@org_required(Action.CANDIDATE_EDIT)
@require_POST
def candidate_child_save(
    request: OrgRequest, candidate_id: str, kind: str, record_id: str | None = None
) -> HttpResponse:
    if kind not in CHILD_FORMS:
        raise Http404
    c = _candidate(request, candidate_id)
    form = CHILD_FORMS[kind](request.POST)
    if not form.is_valid():
        messages.error(request, "; ".join(f"{k}: {v[0]}" for k, v in form.errors.items()))
        return redirect("web:candidate_detail", candidate_id=c.pk)
    data = {k: v for k, v in form.cleaned_data.items()}
    try:
        if record_id:
            services.edit_child(c, kind, record_id, data, request.user)
        else:
            services.add_child(c, kind, data, request.user)
    except services.CHILD_MODELS[kind].DoesNotExist as exc:
        raise Http404 from exc
    messages.success(request, f"{kind.title()} saved.")
    return redirect("web:candidate_detail", candidate_id=c.pk)


@org_required(Action.CANDIDATE_EDIT)
@require_POST
def candidate_child_delete(
    request: OrgRequest, candidate_id: str, kind: str, record_id: str
) -> HttpResponse:
    if kind not in CHILD_FORMS:
        raise Http404
    c = _candidate(request, candidate_id)
    try:
        services.delete_child(c, kind, record_id, request.user)
    except services.CHILD_MODELS[kind].DoesNotExist as exc:
        raise Http404 from exc
    messages.success(request, f"{kind.title()} removed. It will not come back on re-parse.")
    return redirect("web:candidate_detail", candidate_id=c.pk)


@org_required(Action.CANDIDATE_EDIT)
@require_POST
def candidate_mark_reviewed(request: OrgRequest, candidate_id: str) -> HttpResponse:
    c = _candidate(request, candidate_id)
    services.mark_reviewed(c, request.user)
    if request.POST.get("next") != "queue":
        messages.success(request, f"{c} marked as reviewed.")
        return redirect("web:candidate_detail", candidate_id=c.pk)
    queue = selectors.review_queue(request.organization).exclude(pk=c.pk)
    nxt = queue.first()
    if nxt is None:
        messages.success(request, f"{c} marked as reviewed. The review queue is now empty.")
        return redirect("web:review_queue")
    messages.success(
        request,
        f"{c} marked as reviewed. You are now looking at the next profile in the queue: {nxt}.",
    )
    return redirect(f"{reverse('web:candidate_detail', args=[nxt.pk])}?queue=1")


@org_required(Action.CANDIDATE_VIEW)
def review_queue(request: OrgRequest) -> HttpResponse:
    page = Paginator(selectors.review_queue(request.organization), 50).get_page(
        request.GET.get("page")
    )
    return render(
        request,
        "web/candidates/review_queue.html",
        {"page": page, "merges": selectors.open_merge_suggestions(request.organization)[:50]},
    )


@org_required(Action.CANDIDATE_EDIT)
@require_POST
def merge_resolve(request: OrgRequest, suggestion_id: str) -> HttpResponse:
    s = get_object_or_404(
        MergeSuggestion.objects.for_org(request.organization),
        pk=suggestion_id,
        status=MergeSuggestion.Status.OPEN,
    )
    merge = request.POST.get("action") == "merge"
    keep = None
    if merge:
        keep_id = request.POST.get("keep") or str(s.candidate_a_id)
        if keep_id not in (str(s.candidate_a_id), str(s.candidate_b_id)):
            raise Http404
        keep = s.candidate_a if keep_id == str(s.candidate_a_id) else s.candidate_b
    kept = services.resolve_merge(s, merge=merge, user=request.user, keep=keep)
    if kept:
        messages.success(request, f"Profiles merged into {kept}.")
        return redirect("web:candidate_detail", candidate_id=kept.pk)
    messages.success(request, "Marked as different people. The pair will not be suggested again.")
    back = request.POST.get("back")
    if back and back in (str(s.candidate_a_id), str(s.candidate_b_id)):
        return redirect("web:candidate_detail", candidate_id=back)
    return redirect("web:review_queue")


@org_required(Action.CANDIDATE_EDIT)
@require_http_methods(["GET", "POST"])
def candidate_merge(request: OrgRequest, candidate_id: str) -> HttpResponse:
    """Manual merge: find the other profile, compare side by side, choose which to keep."""
    c = _candidate(request, candidate_id)
    org = request.organization
    active = Candidate.objects.for_org(org).filter(status=Candidate.Status.ACTIVE).exclude(pk=c.pk)
    other_id = request.POST.get("other") or request.GET.get("with")
    other = None
    if other_id:
        try:
            other = active.filter(pk=other_id).first()
        except (ValueError, ValidationError):
            other = None
        if other is None:
            raise Http404
    if request.method == "POST":
        if other is None:
            raise Http404
        keep_id = request.POST.get("keep")
        if keep_id not in (str(c.pk), str(other.pk)):
            messages.error(request, "Choose which profile to keep.")
            return redirect(f"{reverse('web:candidate_merge', args=[c.pk])}?with={other.pk}")
        keep, drop = (c, other) if keep_id == str(c.pk) else (other, c)
        try:
            kept = services.merge_candidates(keep, drop, user=request.user)
        except services.MergeError as exc:
            messages.error(request, str(exc))
            return redirect("web:candidate_detail", candidate_id=c.pk)
        messages.success(request, f"Profiles merged into {kept}.")
        return redirect("web:candidate_detail", candidate_id=kept.pk)
    q = request.GET.get("q", "").strip()[:200]
    matches = active.none()
    if q:
        from apps.core import crypto

        if "@" in q:
            matches = active.filter(email_hashes__overlap=[crypto.blind_index(q)])
        else:
            matches = active.filter(full_name__icontains=q)
    pair = (
        [selectors.candidate_detail(org, c.pk), selectors.candidate_detail(org, other.pk)]
        if other
        else []
    )
    return render(
        request,
        "web/candidates/merge.html",
        {
            "c": c,
            "q": q,
            "matches": matches.order_by("full_name")[:20],
            "other": other,
            "pair": pair,
        },
    )
