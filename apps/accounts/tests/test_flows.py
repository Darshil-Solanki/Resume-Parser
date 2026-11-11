import time

import pytest
from django.urls import reverse
from django.utils.crypto import get_random_string

from apps.accounts.models import Membership, Organization, Role
from apps.accounts.tests.factories import UserFactory
from apps.compliance.models import AuditEvent

pytestmark = pytest.mark.django_db


def test_signup_lands_on_onboarding_but_cannot_create_an_org(client):
    new_password = get_random_string(20)
    resp = client.post(
        reverse("account_signup"),
        {
            "email": "Founder@Example.com",
            "password1": new_password,
            "password2": new_password,
        },
    )
    assert resp.status_code == 302
    assert resp["Location"] == reverse("web:onboarding")
    assert "not in an organization" in client.get(reverse("web:onboarding")).content.decode()
    assert client.post(reverse("web:onboarding"), {"name": "Acme"}).status_code == 403
    assert not Organization.objects.filter(name="Acme").exists()


def test_superuser_creates_org_with_one_owner(client_for):
    root = UserFactory(is_superuser=True, is_staff=True)
    founder = UserFactory(email="founder@example.com")  # signed up, in no organization
    c = client_for(root)
    c.post(reverse("web:onboarding"), {"name": "Acme Hiring", "owner_email": "Founder@Example.com"})
    org = Organization.objects.get(name="Acme Hiring")
    m = Membership.objects.get(org=org)
    assert (m.role, m.user) == (Role.OWNER, founder)
    assert AuditEvent.objects.filter(org_id=org.pk, action="org.created").exists()
    # A brand-new address gets an account with a one-time temporary password.
    resp = c.post(
        reverse("web:onboarding"),
        {"name": "Beta", "owner_email": "boss@beta.example"},
        follow=True,
    )
    assert "Temporary password" in resp.content.decode()
    assert Membership.objects.get(org__name="Beta").user.email == "boss@beta.example"


def test_owner_of_one_org_cannot_be_made_owner_of_another(client_for, member_factory):
    taken = member_factory(role=Role.OWNER)
    root = UserFactory(is_superuser=True, is_staff=True)
    resp = client_for(root).post(
        reverse("web:onboarding"), {"name": "Gamma", "owner_email": taken.user.email}
    )
    assert "cannot be added" in resp.content.decode()
    assert not Organization.objects.filter(name="Gamma").exists()


def test_database_allows_one_owner_and_one_org_per_user(member_factory, org, other_org):
    from django.db import IntegrityError, transaction

    owner = member_factory(role=Role.OWNER)
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(user=UserFactory(), org=org, role=Role.OWNER)
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(user=owner.user, org=other_org, role=Role.RECRUITER)


def test_user_without_org_is_sent_to_onboarding(client_for):
    resp = client_for(UserFactory()).get(reverse("web:dashboard"))
    assert resp.status_code == 302
    assert resp["Location"] == reverse("web:onboarding")


def test_anonymous_redirected_to_login(client):
    resp = client.get(reverse("web:dashboard"))
    assert resp.status_code == 302
    assert reverse("account_login") in resp["Location"]


@pytest.mark.parametrize("role", [Role.OWNER, Role.ADMIN, Role.AUDITOR])
def test_mfa_required_roles_are_forced_to_enrol(member_factory, client_for, role):
    m = member_factory(role=role, mfa=False)
    resp = client_for(m.user).get(reverse("web:dashboard"))
    assert resp.status_code == 302
    assert resp["Location"] == reverse("mfa_activate_totp")


def test_mfa_page_reachable_while_enrolment_pending(member_factory, client_for):
    m = member_factory(role=Role.ADMIN, mfa=False)
    resp = client_for(m.user).get(reverse("mfa_activate_totp"))
    # allauth asks for a fresh password first; crucially it is not bounced back to itself.
    assert resp.status_code == 200 or "reauthenticate" in resp["Location"]


def test_recruiter_does_not_need_mfa(member_factory, client_for):
    m = member_factory(role=Role.RECRUITER, mfa=False)
    assert client_for(m.user).get(reverse("web:dashboard")).status_code == 200


def test_session_idle_timeout_logs_out(member_factory, client_for, settings):
    settings.SESSION_IDLE_TIMEOUT_SECONDS = 10
    c = client_for(member_factory().user)
    assert c.get(reverse("web:dashboard")).status_code == 200
    session = c.session
    session["last_activity_ts"] = int(time.time()) - 60
    session.save()
    resp = c.get(reverse("web:dashboard"))
    assert resp.status_code == 302
    assert reverse("account_login") in resp["Location"]


def test_member_of_another_org_cannot_be_added(member_factory, client_for, other_org):
    elsewhere = member_factory(organization=other_org)
    admin = member_factory(role=Role.ADMIN)
    resp = client_for(admin.user).post(
        reverse("web:members"), {"email": elsewhere.user.email, "role": Role.RECRUITER}
    )
    assert "cannot be added" in resp.content.decode()
    assert Membership.objects.filter(user=elsewhere.user).count() == 1


class TestMembers:
    def test_admin_adds_changes_and_removes(self, member_factory, client_for, org):
        admin = member_factory(role=Role.ADMIN)
        newbie = UserFactory.create(email="new@example.com")
        c = client_for(admin.user)
        c.post(reverse("web:members"), {"email": "NEW@example.com", "role": Role.RECRUITER})
        m = Membership.objects.get(user=newbie, org=org)
        assert m.role == Role.RECRUITER
        resp = c.post(
            reverse("web:member_role", args=[m.pk]), {"role": Role.AUDITOR}, HTTP_HX_REQUEST="true"
        )
        assert resp.status_code == 200
        m.refresh_from_db()
        assert m.role == Role.AUDITOR
        c.post(reverse("web:member_remove", args=[m.pk]))
        assert not Membership.objects.filter(pk=m.pk).exists()
        actions = set(AuditEvent.objects.filter(org_id=org.pk).values_list("action", flat=True))
        assert {"member.added", "member.role_changed", "member.removed"} <= actions

    def test_cannot_grant_or_remove_owner(self, member_factory, client_for):
        admin = member_factory(role=Role.ADMIN)
        owner = member_factory(role=Role.OWNER)
        c = client_for(admin.user)
        c.post(reverse("web:member_role", args=[owner.pk]), {"role": Role.RECRUITER})
        c.post(reverse("web:member_remove", args=[owner.pk]))
        owner.refresh_from_db()
        assert owner.role == Role.OWNER

    def test_recruiter_forbidden(self, member_factory, client_for):
        c = client_for(member_factory(role=Role.RECRUITER).user)
        assert c.get(reverse("web:members")).status_code == 403


def test_rest_api_is_gone(member_factory, client_for):
    """The REST API was removed; nothing under /api/ is routed."""
    c = client_for(member_factory().user)
    for path in ("/api/v1/me", "/api/v1/candidates", "/api/v1/schema/", "/api/v1/docs/"):
        assert c.get(path).status_code == 404
