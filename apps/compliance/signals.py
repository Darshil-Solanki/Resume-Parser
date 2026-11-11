import hashlib
from typing import Any

from allauth.mfa.signals import authenticator_added, authenticator_removed
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from apps.compliance.services import record_event


def _org_ids(user: Any) -> list[Any]:
    if user is None or not getattr(user, "pk", None):
        return [None]
    ids = list(user.memberships.values_list("org_id", flat=True))
    return ids or [None]


def _record_for_user_orgs(user: Any, action: str, request: Any, **kwargs: Any) -> None:
    for org_id in _org_ids(user):
        record_event(org=org_id, actor=user, action=action, request=request, **kwargs)


@receiver(user_logged_in)
def _on_login(sender: Any, request: Any, user: Any, **_: Any) -> None:
    _record_for_user_orgs(user, "auth.login", request)


@receiver(user_logged_out)
def _on_logout(sender: Any, request: Any, user: Any, **_: Any) -> None:
    if user is not None:
        _record_for_user_orgs(user, "auth.logout", request)


@receiver(user_login_failed)
def _on_login_failed(
    sender: Any, credentials: dict[str, Any], request: Any = None, **_: Any
) -> None:
    identifier = str(credentials.get("email") or credentials.get("username") or "").lower()
    record_event(
        action="auth.login_failed",
        request=request,
        metadata={"identifier_sha256": hashlib.sha256(identifier.encode()).hexdigest()},
    )


@receiver(authenticator_added)
def _on_mfa_added(sender: Any, request: Any, user: Any, authenticator: Any, **_: Any) -> None:
    _record_for_user_orgs(user, "auth.mfa_added", request, metadata={"type": authenticator.type})


@receiver(authenticator_removed)
def _on_mfa_removed(sender: Any, request: Any, user: Any, authenticator: Any, **_: Any) -> None:
    _record_for_user_orgs(user, "auth.mfa_removed", request, metadata={"type": authenticator.type})
