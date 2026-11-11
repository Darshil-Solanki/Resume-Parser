from django.contrib import messages
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.permissions import Action
from apps.compliance.services import record_event
from apps.core.types import OrgRequest
from apps.integrations import services as integration_services
from apps.integrations.models import InboundMailbox, InboundMessage
from apps.web.decorators import org_required
from apps.web.forms import MailboxForm, OrgSettingsForm


@org_required(Action.ORG_SETTINGS_MANAGE)
@require_http_methods(["GET", "POST"])
def org_settings(request: OrgRequest) -> HttpResponse:
    org = request.organization
    current = {k: org.setting(k) for k in OrgSettingsForm.base_fields}
    form = OrgSettingsForm(request.POST or None, initial=current)
    if request.method == "POST" and form.is_valid():
        changed = {k: v for k, v in form.cleaned_data.items() if current.get(k) != v}
        org.settings = {**(org.settings or {}), **form.cleaned_data}
        org.save(update_fields=["settings", "updated_at"])
        if "retention_days" in changed:
            from apps.candidates.services import apply_retention_policy

            n = apply_retention_policy(org, form.cleaned_data["retention_days"])
            messages.info(request, f"Retention dates recalculated for {n} candidate(s).")
        record_event(
            org=org,
            actor=request.user,
            action="org.settings_changed",
            target=org,
            metadata={"fields": sorted(changed)},
        )
        messages.success(request, "Settings saved.")
        return redirect("web:org_settings")
    return render(request, "web/settings/org.html", {"form": form})


@org_required(Action.INTEGRATIONS_MANAGE)
@require_http_methods(["GET", "POST"])
def mailboxes(request: OrgRequest) -> HttpResponse:
    org = request.organization
    form = MailboxForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        mb_id = request.POST.get("mailbox_id")
        mb = get_object_or_404(InboundMailbox.objects.for_org(org), pk=mb_id) if mb_id else None
        try:
            integration_services.save_mailbox(
                org, user=request.user, data=form.cleaned_data, mailbox=mb
            )
            messages.success(request, "Mailbox saved.")
        except integration_services.MailboxError as exc:
            messages.error(request, str(exc))
        return redirect("web:mailboxes")
    return render(
        request,
        "web/settings/mailboxes.html",
        {
            "mailboxes": InboundMailbox.objects.for_org(org).order_by("created_at"),
            "form": form,
            "enable_blocker": integration_services.can_enable(org),
        },
    )


@org_required(Action.INTEGRATIONS_MANAGE)
@require_POST
def mailbox_rotate(request: OrgRequest, mailbox_id: str) -> HttpResponse:
    mb = get_object_or_404(InboundMailbox.objects.for_org(request.organization), pk=mailbox_id)
    integration_services.rotate_token(mb, user=request.user)
    messages.success(request, "New address generated. Update your forwarding rules.")
    return redirect("web:mailboxes")


@org_required(Action.AUDIT_VIEW)
def quarantine(request: OrgRequest) -> HttpResponse:
    qs = InboundMessage.objects.for_org(request.organization).select_related("mailbox")
    status = request.GET.get("status", "quarantined")
    if status in InboundMessage.Status.values:
        qs = qs.filter(status=status)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "web/settings/quarantine.html",
        {"page": page, "status": status, "statuses": InboundMessage.Status},
    )
