import time
from collections.abc import Callable
from urllib.parse import urlencode

import structlog
from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from apps.accounts.selectors import resolve_active_membership

ACTIVE_ORG_SESSION_KEY = "active_org_id"


class ActiveOrganizationMiddleware:
    """Resolves ``request.organization`` / ``request.membership`` from the session."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.organization = None  # type: ignore[attr-defined]
        request.membership = None  # type: ignore[attr-defined]
        if request.user.is_authenticated:
            membership = resolve_active_membership(
                request.user, request.session.get(ACTIVE_ORG_SESSION_KEY)
            )
            if membership is not None:
                request.session[ACTIVE_ORG_SESSION_KEY] = str(membership.org_id)
                request.organization = membership.org  # type: ignore[attr-defined]
                request.membership = membership  # type: ignore[attr-defined]
                structlog.contextvars.bind_contextvars(
                    org_id=str(membership.org_id), user_id=str(request.user.pk)
                )
        return self.get_response(request)


# Paths reachable while MFA enrolment is pending.
_MFA_EXEMPT_PREFIXES = ("/accounts/", "/static/", "/healthz", "/readyz")


class EnforceMfaMiddleware:
    """Owners, admins and auditors must enrol TOTP before using the app."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        membership = getattr(request, "membership", None)
        if (
            membership is not None
            and membership.requires_mfa
            and not request.path.startswith(_MFA_EXEMPT_PREFIXES)
            and not _has_totp(request.user)
        ):
            return redirect(reverse("mfa_activate_totp"))
        return self.get_response(request)


def _has_totp(user: object) -> bool:
    from allauth.mfa.models import Authenticator

    return Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists()


class SessionIdleTimeoutMiddleware:
    """Logs out sessions idle for longer than ``SESSION_IDLE_TIMEOUT_SECONDS``."""

    key = "last_activity_ts"

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.user.is_authenticated:
            now = int(time.time())
            last = request.session.get(self.key)
            if last is not None and now - int(last) > settings.SESSION_IDLE_TIMEOUT_SECONDS:
                logout(request)
                return redirect(f"{reverse('account_login')}?{urlencode({'next': request.path})}")
            request.session[self.key] = now
        return self.get_response(request)
