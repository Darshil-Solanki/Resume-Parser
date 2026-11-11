import secrets

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.permissions import Action
from apps.compliance.services import record_event
from apps.core import crypto
from apps.core.logging import get_logger
from apps.core.types import OrgRequest
from apps.integrations import gmail
from apps.integrations.gmail_sync import disconnect
from apps.integrations.models import EmailConnection
from apps.web.decorators import org_required

STATE_KEY = "gmail_oauth"
log = get_logger(__name__)


def _client() -> gmail.GmailClient:
    return gmail.GmailClient()


def _org_allows(request: OrgRequest) -> bool:
    return bool(request.organization.setting("gmail_enabled")) and bool(
        settings.GOOGLE_OAUTH_CLIENT_ID
    )


@org_required(Action.DOCUMENT_UPLOAD)
def gmail_home(request: OrgRequest) -> HttpResponse:
    conns = EmailConnection.objects.for_org(request.organization).filter(user=request.user)
    return render(
        request, "web/settings/gmail.html", {"connections": conns, "allowed": _org_allows(request)}
    )


@org_required(Action.DOCUMENT_UPLOAD)
@require_POST
def gmail_connect(request: OrgRequest) -> HttpResponse:
    if not _org_allows(request):
        messages.error(request, "An admin must enable the Gmail integration first.")
        return redirect("web:gmail")
    verifier, challenge = gmail.pkce_pair()
    state = secrets.token_urlsafe(32)
    request.session[STATE_KEY] = {
        "state": state,
        "verifier": verifier,
        "org": str(request.organization.pk),
    }
    return redirect(gmail.authorization_url(state, challenge))


@org_required(Action.DOCUMENT_UPLOAD)
def gmail_callback(request: OrgRequest) -> HttpResponse:
    pending = request.session.pop(STATE_KEY, None)
    if (
        not pending
        or not secrets.compare_digest(pending["state"], request.GET.get("state", ""))
        or pending["org"] != str(request.organization.pk)
    ):
        messages.error(request, "Gmail connection failed: invalid or expired state.")
        return redirect("web:gmail")
    if "error" in request.GET or "code" not in request.GET:
        messages.error(request, "Gmail access was not granted.")
        return redirect("web:gmail")
    client = _client()
    try:
        tokens = client.exchange_code(request.GET["code"], pending["verifier"])
        if not tokens.refresh_token:
            raise gmail.GmailError("no refresh token")
        if set(gmail.SCOPES) - set(tokens.scope.split()):
            raise gmail.GmailError("read-only scope not granted")
        account = client.profile()["emailAddress"]
    except (gmail.GmailError, KeyError) as exc:
        log.warning("gmail.connect_failed", error=str(exc)[:200])
        messages.error(request, "Gmail connection failed. Please try again.")
        return redirect("web:gmail")
    conn, _ = EmailConnection.all_objects.update_or_create(
        org=request.organization,
        user=request.user,
        account_email=account.lower(),
        defaults={
            "refresh_token_ciphertext": crypto.encrypt_field(tokens.refresh_token),
            "scopes": tokens.scope.split(),
            "status": EmailConnection.Status.PENDING_LABEL,
            "history_id": "",
            "last_error": "",
        },
    )
    record_event(
        org=request.organization,
        actor=request.user,
        action="integration.gmail_connected",
        target=conn,
        request=request,
    )
    return redirect("web:gmail_label", connection_id=conn.pk)


@org_required(Action.DOCUMENT_UPLOAD)
@require_http_methods(["GET", "POST"])
def gmail_label(request: OrgRequest, connection_id: str) -> HttpResponse:
    conn = get_object_or_404(
        EmailConnection.objects.for_org(request.organization), pk=connection_id, user=request.user
    )
    client = _client()
    try:
        client.refresh(crypto.decrypt_field(conn.refresh_token_ciphertext))
        labels = [lb for lb in client.labels() if lb.get("type") == "user"]
    except Exception as exc:  # network, revoked token, Google API error
        log.warning("gmail.labels_failed", connection_id=str(conn.pk), error=str(exc)[:200])
        messages.error(request, "Could not load your Gmail labels. Reconnect and try again.")
        return redirect("web:gmail")
    if request.method == "POST":
        chosen = next((lb for lb in labels if lb["id"] == request.POST.get("label_id")), None)
        if chosen is None:
            messages.error(request, "Choose one of your labels.")
        else:
            conn.label_id, conn.label_name = chosen["id"], chosen["name"]
            conn.status, conn.history_id = EmailConnection.Status.ACTIVE, ""
            conn.save()
            record_event(
                org=request.organization,
                actor=request.user,
                action="integration.gmail_label_set",
                target=conn,
                metadata={"label": chosen["name"]},
            )
            messages.success(
                request, f"Only messages labelled “{chosen['name']}” will be processed."
            )
            return redirect("web:gmail")
    return render(request, "web/settings/gmail_label.html", {"conn": conn, "labels": labels})


@org_required(Action.DOCUMENT_UPLOAD)
@require_POST
def gmail_disconnect(request: OrgRequest, connection_id: str) -> HttpResponse:
    conn = get_object_or_404(
        EmailConnection.objects.for_org(request.organization), pk=connection_id, user=request.user
    )
    disconnect(conn, actor=request.user, client=_client())
    messages.success(request, "Disconnected. Google access was revoked and tokens deleted.")
    return redirect("web:gmail")
