from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.accounts.permissions import Action, can
from apps.candidates.models import Candidate
from apps.compliance import privacy
from apps.compliance.models import DataSubjectRequest
from apps.compliance.services import record_event, verify_chain
from apps.core import crypto
from apps.core.types import OrgRequest
from apps.web.decorators import org_required

PURGE_WINDOW_DAYS = 30


def _candidate(request: OrgRequest, candidate_id: str) -> Candidate:
    c = Candidate.objects.for_org(request.organization).filter(pk=candidate_id).first()
    if c is None:
        raise Http404
    return c


@org_required(Action.DSAR_MANAGE)
def dsar(request: OrgRequest) -> HttpResponse:
    email = request.GET.get("email", "").strip()
    matches = []
    if email:
        matches = list(
            Candidate.objects.for_org(request.organization).filter(
                email_hashes__overlap=[crypto.blind_index(email)]
            )
        )
        record_event(
            org=request.organization,
            actor=request.user,
            action="dsar.lookup",
            request=request,
            metadata={"matches": len(matches)},
        )
    return render(
        request,
        "web/compliance/dsar.html",
        {
            "email": email,
            "matches": matches,
            "requests": DataSubjectRequest.objects.filter(org_id=request.organization.pk)[:100],
            "purges": privacy.upcoming_purges(request.organization, days=PURGE_WINDOW_DAYS)[:200],
            "purge_window": PURGE_WINDOW_DAYS,
        },
    )


@org_required(Action.DSAR_MANAGE)
@require_POST
def dsar_export(request: OrgRequest, candidate_id: str) -> HttpResponse:
    c = _candidate(request, candidate_id)
    req = privacy.open_request(c, kind=DataSubjectRequest.Kind.ACCESS, user=request.user)
    data = privacy.export_candidate(c, actor=request.user)
    req.status, req.completed_at = DataSubjectRequest.Status.COMPLETED, req.created_at
    req.save(update_fields=["status", "completed_at"])
    resp = HttpResponse(data, content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="candidate-{c.pk}.zip"'
    resp["Cache-Control"] = "no-store"
    return resp


@org_required(Action.DSAR_MANAGE)
@require_POST
def dsar_erase(request: OrgRequest, candidate_id: str) -> HttpResponse:
    c = _candidate(request, candidate_id)
    if request.POST.get("confirm") != "ERASE":
        messages.error(request, "Type ERASE to confirm.")
        return redirect(
            f"{reverse('web:dsar')}?{urlencode({'email': request.POST.get('email', '')[:254]})}"
        )
    if request.POST.get("reason") == "consent_withdrawn":
        req = privacy.withdraw_consent(c, actor=request.user)
    else:
        req = privacy.open_request(
            c,
            kind=DataSubjectRequest.Kind.ERASURE,
            user=request.user,
            reason="data_subject_request",
        )
        req = privacy.complete_erasure(req, actor=request.user)
    if req.status == DataSubjectRequest.Status.COMPLETED:
        messages.success(request, "Erased from the database, file storage and search index.")
    else:
        messages.error(request, f"Erasure incomplete; will retry. {req.verification}")
    return redirect("web:dsar")


@org_required(Action.DSAR_MANAGE)
@require_POST
def dsar_rectify(request: OrgRequest, candidate_id: str) -> HttpResponse:
    """Record a rectification request; the correction itself is made on the profile page."""
    c = _candidate(request, candidate_id)
    what = request.POST.get("reason", "").strip()
    if not what:
        messages.error(request, "Describe what the candidate asked to correct.")
        return redirect(
            f"{reverse('web:dsar')}?{urlencode({'email': request.POST.get('email', '')[:254]})}"
        )
    privacy.open_request(
        c, kind=DataSubjectRequest.Kind.RECTIFICATION, user=request.user, reason=what
    )
    messages.success(
        request,
        "Rectification request recorded. Correct the profile, then mark the request completed.",
    )
    if can(request.membership, Action.CANDIDATE_EDIT):
        return redirect("web:candidate_detail", candidate_id=c.pk)
    return redirect("web:dsar")


@org_required(Action.DSAR_MANAGE)
@require_POST
def dsar_complete(request: OrgRequest, request_id: str) -> HttpResponse:
    req = DataSubjectRequest.objects.filter(
        pk=request_id,
        org_id=request.organization.pk,
        kind=DataSubjectRequest.Kind.RECTIFICATION,
    ).first()
    if req is None:
        raise Http404
    privacy.complete_rectification(req, user=request.user)
    messages.success(request, "Rectification request marked completed.")
    return redirect("web:dsar")


@org_required(Action.AUDIT_VIEW)
@require_POST
def audit_verify(request: OrgRequest) -> HttpResponse:
    result = verify_chain(str(request.organization.pk))
    record_event(
        org=request.organization,
        actor=request.user,
        action="audit.chain_verified",
        metadata={"ok": result.ok, "events": result.events_checked},
    )
    if result.ok:
        messages.success(request, f"Audit chain intact ({result.events_checked} events).")
    else:
        messages.error(request, f"Audit chain BROKEN at #{result.first_bad_seq}: {result.reason}")
    return redirect("web:audit_log")
