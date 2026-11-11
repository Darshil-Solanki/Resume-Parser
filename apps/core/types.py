"""Typed request for views behind ``org_required`` (user, org and membership are resolved)."""

from typing import TYPE_CHECKING

from django.http import HttpRequest

if TYPE_CHECKING:
    from django_htmx.middleware import HtmxDetails

    from apps.accounts.models import Membership, Organization, User


class AuthedRequest(HttpRequest):
    user: "User"  # type: ignore[assignment]
    htmx: "HtmxDetails"


class OrgRequest(AuthedRequest):
    organization: "Organization"
    membership: "Membership"
