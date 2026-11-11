import math
import time
from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.internal import ratelimit as _rl
from django import forms
from django.conf import settings
from django.http import HttpRequest
from django.urls import reverse

from apps.accounts.models import Membership


def wait_text(seconds: float) -> str:
    """'1 minute', '4 minutes', '1 hour' … for lockout messages."""
    minutes = max(1, math.ceil(seconds / 60))
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = math.ceil(minutes / 60)
    return f"{hours} hour{'s' if hours != 1 else ''}"


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        return bool(settings.ACCOUNT_ALLOW_REGISTRATION)

    def get_login_redirect_url(self, request: HttpRequest) -> str:
        has_org = Membership.objects.filter(user_id=request.user.pk).exists()  # type: ignore[misc]
        if not has_org:
            return reverse("web:onboarding")
        return super().get_login_redirect_url(request)

    def get_signup_redirect_url(self, request: HttpRequest) -> str:
        return reverse("web:onboarding")

    def get_password_change_redirect_url(self, request: HttpRequest) -> str:
        # ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE signs the user out. allauth's default target (the
        # change-password page) then needs a login and sends them back there after signing in
        # with the new password. Go to a plain sign-in page instead (the "password changed"
        # notice shows there), or to My account if the session was kept.
        if request.user.is_authenticated:
            return reverse("web:my_account")
        return reverse("account_login")

    def add_message(
        self,
        request: HttpRequest,
        level: int,
        message_template: str | None = None,
        message_context: dict[str, Any] | None = None,
        extra_tags: str = "",
        message: str | None = None,
    ) -> None:
        # Password resets and changes sign the session out (a reset link opened while signed in
        # as someone else; ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE). The "You have signed out." notice
        # would then greet the user on the sign-in page and read like an error; the "password
        # changed" notice is enough.
        if message_template == "account/messages/logged_out.txt" and request.path.startswith(
            (reverse("account_reset_password"), reverse("account_change_password"))
        ):
            return
        super().add_message(
            request,
            level,
            message_template=message_template,
            message_context=message_context,
            extra_tags=extra_tags,
            message=message,
        )

    def pre_authenticate(self, request: HttpRequest, **credentials: Any) -> None:
        try:
            super().pre_authenticate(request, **credentials)
        except forms.ValidationError as exc:
            if getattr(exc, "code", None) != "too_many_login_attempts":
                raise
            wait = self._login_wait_seconds(request, **credentials)
            raise forms.ValidationError(
                "Too many failed sign-in attempts. Please wait "
                f"{wait_text(wait)} before trying again, or reset your password.",
                code="too_many_login_attempts",
            ) from exc

    def _login_wait_seconds(self, request: HttpRequest, **credentials: Any) -> float:
        """Seconds until the blocking ``login_failed`` rate limit lets another attempt in."""
        from django.core.cache import cache

        key = self._get_login_attempts_cache_key(request, **credentials)
        now, wait = time.time(), 0.0
        for rate in _rl.get_rates(app="allauth.account", action="login_failed"):
            cache_key = _rl.get_cache_key(
                request, app="allauth.account", action="login_failed", rate=rate, key=key
            )
            history = [t for t in cache.get(cache_key, []) if t > now - rate.duration]
            if len(history) >= rate.amount:
                # The oldest attempt that still counts must expire before a slot frees up.
                oldest = sorted(history, reverse=True)[rate.amount - 1]
                wait = max(wait, oldest + rate.duration - now)
        return wait or 60.0
