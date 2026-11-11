import pytest
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from apps.accounts.models import Role
from apps.compliance import append_only
from apps.compliance.models import AuditEvent
from apps.compliance.services import GENESIS_HASH, record_event, verify_chain

pytestmark = pytest.mark.django_db


def test_chain_links_and_verifies(org):
    e1 = record_event(org=org, action="a.one")
    e2 = record_event(org=org, action="a.two", metadata={"k": 1})
    assert (e1.seq, e1.prev_hash) == (1, GENESIS_HASH)
    assert (e2.seq, e2.prev_hash) == (2, e1.hash)
    assert verify_chain(str(org.pk)).ok


def test_chains_are_per_org(org, other_org):
    record_event(org=org, action="x")
    e = record_event(org=other_org, action="y")
    assert e.seq == 1


def test_update_and_delete_are_blocked_by_trigger(org):
    e = record_event(org=org, action="a")
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditEvent.objects.filter(pk=e.pk).update(action="tampered")
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditEvent.objects.filter(pk=e.pk).delete()


def test_tampering_is_detected(org):
    record_event(org=org, action="a")
    e2 = record_event(org=org, action="b")
    record_event(org=org, action="c")
    with connection.cursor() as cur:  # simulate a privileged attacker bypassing the trigger
        if connection.vendor == "postgresql":
            cur.execute("ALTER TABLE compliance_auditevent DISABLE TRIGGER USER")
            cur.execute("UPDATE compliance_auditevent SET action='forged' WHERE id=%s", [e2.pk])
            cur.execute("ALTER TABLE compliance_auditevent ENABLE TRIGGER USER")
        else:
            for sql in append_only.SQLITE_REVERSE:
                cur.execute(sql)
            cur.execute("UPDATE compliance_auditevent SET action='forged' WHERE id=%s", [e2.pk])
            for sql in append_only.SQLITE_FORWARD:
                cur.execute(sql)
    result = verify_chain(str(org.pk))
    assert not result.ok
    assert result.first_bad_seq == 2
    assert result.reason == "hash mismatch"
    with pytest.raises(CommandError):
        call_command("verify_audit_chain", chain=str(org.pk))


def test_login_and_failed_login_are_audited(member_factory, client):
    m = member_factory(mfa=False)
    client.post(reverse("account_login"), {"login": m.user.email, "password": "wrong-password"})
    client.post(
        reverse("account_login"), {"login": m.user.email, "password": "correct-horse-battery"}
    )
    actions = list(AuditEvent.objects.values_list("action", flat=True))
    assert "auth.login_failed" in actions
    assert AuditEvent.objects.filter(
        org_id=m.org_id, action="auth.login", actor_id=str(m.user.pk)
    ).exists()
    failed = AuditEvent.objects.get(action="auth.login_failed")
    assert m.user.email not in str(failed.metadata)


def test_audit_view_scoped_to_org_and_role(member_factory, client_for, org, other_org):
    record_event(org=org, action="mine.event")
    record_event(org=other_org, action="theirs.event")
    auditor = member_factory(role=Role.AUDITOR)
    body = client_for(auditor.user).get(reverse("web:audit_log")).content.decode()
    assert "Mine: event" in body  # unknown actions still read as words, not codes
    assert "Theirs: event" not in body
    recruiter = member_factory(role=Role.RECRUITER)
    assert client_for(recruiter.user).get(reverse("web:audit_log")).status_code == 403


def test_login_with_totp_stops_at_second_factor(member_factory, client):
    m = member_factory(mfa=True)
    resp = client.post(
        reverse("account_login"), {"login": m.user.email, "password": "correct-horse-battery"}
    )
    assert resp.status_code == 302
    assert "2fa/authenticate" in resp["Location"]
    assert not AuditEvent.objects.filter(action="auth.login").exists()
