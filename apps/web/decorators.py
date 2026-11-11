from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

from apps.accounts.permissions import Action, can


def org_required(action: Action | None = None) -> Callable[..., Any]:
    """Login + active organization (+ optional RBAC action) for HTMX/HTML views."""

    def decorator(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @login_required
        @wraps(view)
        def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            membership = getattr(request, "membership", None)
            if membership is None:
                return redirect("web:onboarding")
            if action is not None and not can(membership, action):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
