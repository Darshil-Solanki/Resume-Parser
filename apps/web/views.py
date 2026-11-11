from datetime import date, datetime, time, timedelta
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts import services as account_services
from apps.accounts.models import Membership
from apps.accounts.permissions import Action, can
from apps.accounts.selectors import org_members, user_memberships
from apps.compliance.describe import CATEGORIES as AUDIT_CATEGORIES
from apps.compliance.describe import describe
from apps.compliance.selectors import org_audit_events
from apps.core.types import AuthedRequest, OrgRequest
from apps.web.decorators import org_required
from apps.web.forms import ASSIGNABLE_ROLES as ROLE_CHOICES
from apps.web.forms import (
    AddMemberForm,
    AuditFilterForm,
    ChangeRoleForm,
    OrganizationForm,
)


@org_required()
def dashboard(request: OrgRequest) -> HttpResponse:
    from apps.candidates.models import Candidate
    from apps.documents.selectors import state_counts
    from apps.jobs.models import JobDescription
    from apps.jobs.services import visible_jobs

    org = request.organization
    staff = can(request.membership, Action.CANDIDATE_VIEW)
    jobs = visible_jobs(org, request.user, request.membership)
    return render(
        request,
        "web/dashboard.html",
        {
            "memberships": user_memberships(request.user),
            "doc_counts": state_counts(org) if staff else None,
            "candidate_count": (
                Candidate.objects.for_org(org).filter(status=Candidate.Status.ACTIVE).count()
                if staff
                else None
            ),
            "review_count": (
                Candidate.objects.for_org(org)
                .filter(status=Candidate.Status.ACTIVE, needs_review=True)
                .count()
                if staff
                else None
            ),
            "open_jobs": jobs.filter(status=JobDescription.Status.OPEN).count(),
            "total_jobs": jobs.count(),
            "my_jobs": _job_pipelines(request, jobs),
            "setup": _setup_checklist(request),
            **_privacy_counts(request),
        },
    )


def _job_pipelines(request: OrgRequest, jobs: Any) -> list[dict[str, Any]] | None:
    """Open jobs with their pipeline stage counts (for anyone who works on the pipeline)."""
    if not can(request.membership, Action.PIPELINE_MANAGE):
        return None
    from apps.jobs.models import JobDescription
    from apps.matching.models import PipelineEntry
    from apps.matching.pipeline import stage_counts

    rows = []
    for job in jobs.filter(status=JobDescription.Status.OPEN).order_by("title")[:20]:
        entries = PipelineEntry.objects.for_org(request.organization).filter(job=job)
        rows.append({"job": job, "counts": stage_counts(entries)})
    return rows


def _setup_checklist(request: OrgRequest) -> list[tuple[str, bool, str]] | None:
    """First steps for owners/admins until everything is done."""
    if not can(request.membership, Action.MEMBERS_MANAGE):
        return None
    from django.urls import reverse

    from apps.documents.models import Document
    from apps.jobs.models import JobDescription

    org = request.organization
    steps = [
        (
            "Invite your team (recruiters, hiring managers, an auditor)",
            Membership.objects.filter(org=org).count() > 1,
            reverse("web:members"),
        ),
        (
            "Check the retention period and AI settings",
            bool(org.settings),
            reverse("web:org_settings"),
        ),
        (
            "Upload the first résumés",
            Document.objects.for_org(org).exists(),
            reverse("web:upload"),
        ),
        (
            "Create the first job and confirm its requirements",
            JobDescription.objects.for_org(org).exists(),
            reverse("web:job_create"),
        ),
    ]
    return None if all(done for _, done, _ in steps) else steps


def _privacy_counts(request: OrgRequest) -> dict[str, int | None]:
    """Open privacy requests and upcoming retention deletions (for DSAR managers)."""
    if not can(request.membership, Action.DSAR_MANAGE):
        return {"open_requests": None, "upcoming_purges": None}
    from apps.compliance.models import DataSubjectRequest
    from apps.compliance.privacy import upcoming_purges

    org = request.organization
    return {
        "open_requests": DataSubjectRequest.objects.filter(
            org_id=org.pk, status=DataSubjectRequest.Status.OPEN
        ).count(),
        "upcoming_purges": upcoming_purges(org, days=30).count(),
    }


@login_required
@require_http_methods(["GET", "POST"])
def onboarding(request: AuthedRequest) -> HttpResponse:
    """People without an organization land here. Only a superuser can create an organization,
    naming its one owner (an existing account that is in no organization, or a new address)."""
    allowed = request.user.is_superuser
    if request.method == "POST" and not allowed:
        raise PermissionDenied
    form = OrganizationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            org, temp_password = account_services.create_organization(
                name=form.cleaned_data["name"],
                owner_email=form.cleaned_data["owner_email"],
                actor=request.user,
            )
        except account_services.MembershipError as exc:
            form.add_error("owner_email", str(exc))
        else:
            msg = f"Created {org.name} with owner {form.cleaned_data['owner_email']}."
            if temp_password:
                msg += (
                    f" Temporary password (shown once): {temp_password}  share it privately; "
                    "the owner must change it and set up two-factor authentication."
                )
                messages.warning(request, msg)
            else:
                messages.success(request, msg + " They must set up two-factor authentication.")
            return redirect("web:onboarding")
    return render(
        request,
        "web/onboarding.html",
        {"form": form, "memberships": user_memberships(request.user), "allowed": allowed},
    )


@login_required
def my_account(request: AuthedRequest) -> HttpResponse:
    """Who you are, your organization and role, your preferences and security links."""
    return render(
        request,
        "web/my_account.html",
        {"memberships": user_memberships(request.user)},
    )


@login_required
@require_POST
def blind_mode(request: AuthedRequest) -> HttpResponse:
    """Turn the user's blind review mode on or off, then go back to where they were."""
    from django.utils.http import url_has_allowed_host_and_scheme

    from apps.compliance.services import record_event

    on = request.POST.get("on") == "1"
    if request.user.blind_mode != on:
        request.user.blind_mode = on
        request.user.save(update_fields=["blind_mode"])
        record_event(
            org=getattr(request, "organization", None),
            actor=request.user,
            action="account.blind_mode_changed",
            metadata={"on": on},
            request=request,
        )
    messages.success(
        request,
        "Blind review mode is on: names, contact details, schools and employers are hidden."
        if on
        else "Blind review mode is off.",
    )
    nxt = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(nxt)
    return redirect("web:my_account")


@org_required(Action.MEMBERS_MANAGE)
@require_http_methods(["GET", "POST"])
def members(request: OrgRequest) -> HttpResponse:
    form = AddMemberForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            _, temp_password = account_services.add_member(
                org=request.organization, actor=request.user, **form.cleaned_data
            )
            if temp_password:
                messages.warning(
                    request,
                    f"Account created for {form.cleaned_data['email']}. Temporary password "
                    f"(shown once): {temp_password}  share it privately and ask them to change "
                    "it under Security after signing in.",
                )
            else:
                messages.success(request, "Member added.")
            return redirect("web:members")
        except account_services.MembershipError as exc:
            form.add_error(None, str(exc))
    return render(
        request,
        "web/members.html",
        {
            "form": form,
            "members": org_members(request.organization),
            "role_choices": ROLE_CHOICES,
        },
    )


@org_required(Action.MEMBERS_MANAGE)
@require_POST
def member_role(request: OrgRequest, membership_id: str) -> HttpResponse:
    membership = get_object_or_404(Membership, pk=membership_id, org=request.organization)
    form = ChangeRoleForm(request.POST)
    error = ""
    if form.is_valid():
        try:
            account_services.change_role(
                membership=membership, actor=request.user, role=form.cleaned_data["role"]
            )
        except account_services.MembershipError as exc:
            error = str(exc)
    else:
        error = "Invalid role."
    return render(
        request,
        "web/partials/member_row.html",
        {
            "m": membership,
            "error": error,
            "role_choices": ROLE_CHOICES,
        },
    )


@org_required(Action.MEMBERS_MANAGE)
@require_POST
def member_remove(request: OrgRequest, membership_id: str) -> HttpResponse:
    membership = get_object_or_404(Membership, pk=membership_id, org=request.organization)
    try:
        account_services.remove_member(membership=membership, actor=request.user)
    except account_services.MembershipError as exc:
        messages.error(request, str(exc))
    return redirect("web:members")


def _day_start(d: date | None) -> datetime | None:
    return timezone.make_aware(datetime.combine(d, time.min)) if d else None


@org_required(Action.AUDIT_VIEW)
def audit_log(request: OrgRequest) -> HttpResponse:
    form = AuditFilterForm(request.GET or None)
    filters = form.cleaned_data if form.is_valid() else {}
    until = filters.get("until")
    category = AUDIT_CATEGORIES.get(filters.get("category") or "")
    qs = org_audit_events(
        request.organization,
        prefixes=category[1] if category else (),
        since=_day_start(filters.get("since")),
        until=_day_start(until + timedelta(days=1)) if until else None,
    )
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    template = "web/partials/audit_rows.html" if request.htmx else "web/audit_log.html"
    return render(
        request,
        template,
        {"form": form, "page": page, "rows": describe(request.organization.pk, page)},
    )
