from typing import Any

from django.db.models import QuerySet

from apps.accounts.models import Membership, Organization, User


def user_memberships(user: User) -> QuerySet[Membership]:
    return Membership.objects.filter(user=user).select_related("org").order_by("org__name")


def resolve_active_membership(user: Any, org_id: Any) -> Membership | None:
    """The membership for ``org_id`` if the user belongs to it, else their first one."""
    memberships = user_memberships(user)
    if org_id:
        chosen = memberships.filter(org_id=org_id).first()
        if chosen is not None:
            return chosen
    return memberships.first()


def org_members(org: Organization) -> QuerySet[Membership]:
    return Membership.objects.filter(org=org).select_related("user").order_by("user__email")
