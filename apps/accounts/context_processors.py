from typing import Any

from django.http import HttpRequest

from apps.accounts.permissions import PERMISSIONS


def active_organization(request: HttpRequest) -> dict[str, Any]:
    membership = getattr(request, "membership", None)
    allowed = (
        {action.value for action, roles in PERMISSIONS.items() if membership.role in roles}
        if membership
        else set()
    )
    return {
        "active_org": getattr(request, "organization", None),
        "active_membership": membership,
        "allowed_actions": allowed,
        # The user's blind-review preference; views may override (e.g. forced for managers).
        "blind": bool(getattr(getattr(request, "user", None), "blind_mode", False)),
    }
