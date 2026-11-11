from django.db import transaction
from django.utils.text import slugify

from apps.accounts.models import Membership, Organization, Role, User
from apps.compliance.services import record_event


class MembershipError(ValueError):
    pass


def _unique_slug(name: str) -> str:
    base = slugify(name)[:60] or "org"
    slug, i = base, 2
    while Organization.objects.filter(slug=slug).exists():
        slug = f"{base}-{i}"
        i += 1
    return slug


def _temporary_password() -> str:
    import secrets

    return secrets.token_urlsafe(12)


def _account_for(email: str, *, org: Organization, actor: User) -> tuple[User, str | None]:
    """The account for ``email`` if it may join ``org``; creates one (with a temporary password,
    returned once) if none exists. A person who is already in an organization cannot be added
    to another one."""
    from allauth.account.models import EmailAddress

    email = email.strip().lower()
    user = User.objects.filter(email__iexact=email).first()
    if user is None:
        temp_password = _temporary_password()
        user = User.objects.create_user(email=email, password=temp_password)
        EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
        record_event(org=org, actor=actor, action="user.created_by_admin", target=user)
        return user, temp_password
    if Membership.objects.filter(user=user).exists():
        # Same wording whether they are here or elsewhere: does not reveal other orgs' members.
        raise MembershipError(
            "This email address already belongs to a member of an organization and cannot be "
            "added. Use a different address."
        )
    return user, None


@transaction.atomic
def create_organization(
    *, name: str, owner_email: str, actor: User
) -> tuple[Organization, str | None]:
    """Superusers only (checked by the caller): create an organization and its single owner.
    Returns (org, temporary password if a new account was created)."""
    org = Organization.objects.create(name=name.strip(), slug=_unique_slug(name))
    owner, temp_password = _account_for(owner_email, org=org, actor=actor)
    Membership.objects.create(user=owner, org=org, role=Role.OWNER)
    record_event(
        org=org, actor=actor, action="org.created", target=org, metadata={"owner_id": str(owner.pk)}
    )
    return org, temp_password


@transaction.atomic
def add_member(
    *, org: Organization, actor: User, email: str, role: str
) -> tuple[Membership, str | None]:
    """Add a member (owners and admins only; checked by the caller). If no account exists yet,
    one is created with a temporary password that is returned once so the admin can pass it on.
    An account that already belongs to an organization (this one or another) cannot be added.
    Returns (membership, temporary_password or None)."""
    if role == Role.OWNER:
        raise MembershipError("An organization has exactly one owner; that role cannot be given.")
    if role not in Role.values:
        raise MembershipError("Unknown role.")
    user, temp_password = _account_for(email, org=org, actor=actor)
    membership = Membership.objects.create(user=user, org=org, role=role)
    record_event(
        org=org,
        actor=actor,
        action="member.added",
        target=membership,
        metadata={"role": role, "user_id": str(user.pk)},
    )
    return membership, temp_password


@transaction.atomic
def change_role(*, membership: Membership, actor: User, role: str) -> Membership:
    if role not in Role.values:
        raise MembershipError("Unknown role.")
    if membership.role == Role.OWNER or role == Role.OWNER:
        raise MembershipError("Owner role cannot be changed here.")
    if membership.user_id == actor.pk:
        raise MembershipError("You cannot change your own role. Ask another admin.")
    old = membership.role
    membership.role = role
    membership.save(update_fields=["role", "updated_at"])
    record_event(
        org=membership.org,
        actor=actor,
        action="member.role_changed",
        target=membership,
        metadata={"from": old, "to": role, "user_id": str(membership.user_id)},
    )
    return membership


@transaction.atomic
def remove_member(*, membership: Membership, actor: User) -> None:
    from apps.jobs.models import JobAccess

    if membership.role == Role.OWNER:
        raise MembershipError("The owner cannot be removed.")
    if membership.user_id == actor.pk:
        raise MembershipError("You cannot remove yourself. Ask another admin.")
    # Job access grants belong to the membership; do not let them return on re-invite.
    JobAccess.all_objects.filter(org=membership.org, user_id=membership.user_id).delete()
    record_event(
        org=membership.org,
        actor=actor,
        action="member.removed",
        target=membership,
        metadata={"user_id": str(membership.user_id)},
    )
    membership.delete()
