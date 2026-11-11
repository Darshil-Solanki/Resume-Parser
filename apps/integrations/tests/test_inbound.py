import base64
import json
import time
from email.message import EmailMessage

import pytest
from django.urls import reverse

from apps.accounts.models import Role
from apps.compliance.models import AuditEvent
from apps.documents.models import Document
from apps.integrations import services
from apps.integrations.inbound import purge_expired_raw, sign
from apps.integrations.models import InboundMessage
from tests.fixtures import files

pytestmark = pytest.mark.django_db
URL = "/integrations/inbound/cloudflare"
PASS = {"spf": "pass", "dkim": "pass", "dmarc": "pass"}


@pytest.fixture
def admin(member_factory, org):
    org.settings = {
        **org.settings,
        "default_legal_basis": "recruiter_forwarded",
        "privacy_notice_url": "https://example.com/privacy",
    }
    org.save()
    return member_factory(role=Role.ADMIN)


@pytest.fixture
def mailbox(admin, org):
    return services.save_mailbox(
        org,
        user=admin.user,
        data={"name": "Resumes", "allowed_domains": "acme-hr.com", "enabled": True},
    )


def mime(sender="jane@acme-hr.com", attachments=(("cv.pdf", files.make_pdf()),)):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "x@in.example.test", "Candidate CV"
    m.set_content("Please see attached.")
    for name, data in attachments:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return m.as_bytes()


def post(
    client,
    mailbox,
    *,
    sender="jane@acme-hr.com",
    auth=PASS,
    raw=None,
    msg_id=None,
    secret="test-webhook-secret",
    ts=None,
):
    body = json.dumps(
        {
            "to": mailbox.address,
            "from": sender,
            "message_id": msg_id or f"<{time.time_ns()}@acme-hr.com>",
            "auth": auth,
            "raw": base64.b64encode(raw or mime(sender)).decode(),
        }
    ).encode()
    ts = ts or str(int(time.time()))
    return client.post(
        URL,
        body,
        content_type="application/json",
        HTTP_X_TIMESTAMP=ts,
        HTTP_X_SIGNATURE=sign(body, ts, secret),
    )


def test_allowlisted_authenticated_sender_creates_documents(
    client, mailbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        resp = post(client, mailbox)
    assert resp.status_code == 202
    m = InboundMessage.all_objects.get()
    assert (m.status, m.attachments_accepted) == ("accepted", 1)
    doc = Document.all_objects.get()
    assert (doc.source, doc.legal_basis, doc.source_message_id) == (
        "email_forward",
        "recruiter_forwarded",
        m.pk,
    )
    assert doc.candidate_id is not None
    assert m.raw_storage_key and m.raw_wrapped_dek


@pytest.mark.parametrize(
    ("sender", "auth", "reason"),
    [
        ("eve@evil.example", PASS, "sender_not_allowed"),
        (
            "jane@acme-hr.com",
            {"spf": "pass", "dkim": "fail", "dmarc": "fail"},
            "sender_not_authenticated",
        ),
    ],
)
def test_quarantine(client, mailbox, sender, auth, reason, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        post(client, mailbox, sender=sender, auth=auth)
    m = InboundMessage.all_objects.get()
    assert (m.status, m.reject_reason) == ("quarantined", reason)
    assert Document.all_objects.count() == 0
    assert AuditEvent.objects.filter(action="inbound.quarantined").exists()


def test_signature_timestamp_and_replay(client, mailbox, django_capture_on_commit_callbacks):
    assert post(client, mailbox, secret="wrong").status_code == 401
    assert post(client, mailbox, ts=str(int(time.time()) - 3600)).status_code == 401
    with django_capture_on_commit_callbacks(execute=True):
        assert post(client, mailbox, msg_id="<same@x>").status_code == 202
        assert post(client, mailbox, msg_id="<same@x>").json()["status"] == "duplicate"
    assert InboundMessage.all_objects.count() == 1


def test_unknown_address_is_indistinguishable(client, mailbox):
    mailbox.address_token = "different"
    resp = post(client, mailbox)
    assert resp.status_code == 202 and resp.json()["id"] is None
    assert InboundMessage.all_objects.count() == 0


def test_non_resume_attachments_ignored(client, mailbox, django_capture_on_commit_callbacks):
    raw = mime(attachments=(("logo.png", b"\x89PNG...."), ("invite.ics", b"BEGIN:VCALENDAR")))
    with django_capture_on_commit_callbacks(execute=True):
        post(client, mailbox, raw=raw)
    m = InboundMessage.all_objects.get()
    assert (m.status, m.reject_reason) == ("rejected", "no_supported_attachments")


def test_mailbox_enable_requires_legal_basis(member_factory, org):
    admin = member_factory(role=Role.ADMIN)
    with pytest.raises(services.MailboxError, match="lawful basis"):
        services.save_mailbox(
            org, user=admin.user, data={"allowed_domains": "x.com", "enabled": True}
        )
    org.settings = {
        **org.settings,
        "default_legal_basis": "consent",
        "privacy_notice_url": "https://e.com/p",
    }
    org.save()
    with pytest.raises(services.MailboxError, match="allowed sender"):
        services.save_mailbox(org, user=admin.user, data={"enabled": True})


def test_raw_message_purged_after_retention(client, mailbox, django_capture_on_commit_callbacks):
    from django.utils import timezone

    with django_capture_on_commit_callbacks(execute=True):
        post(client, mailbox)
    InboundMessage.all_objects.update(raw_expires_at=timezone.now())
    assert purge_expired_raw() == 1
    assert InboundMessage.all_objects.get().raw_storage_key == ""


def test_admin_ui(admin, mailbox, client_for, member_factory):
    c = client_for(admin.user)
    assert mailbox.address in c.get(reverse("web:mailboxes")).content.decode()
    old = mailbox.address_token
    c.post(reverse("web:mailbox_rotate", args=[mailbox.pk]))
    mailbox.refresh_from_db()
    assert mailbox.address_token != old
    assert c.get(reverse("web:quarantine")).status_code == 200
    recruiter = member_factory(role=Role.RECRUITER)
    assert client_for(recruiter.user).get(reverse("web:mailboxes")).status_code == 403
    resp = c.post(
        reverse("web:org_settings"),
        {
            "retention_days": 90,
            "default_legal_basis": "consent",
            "privacy_notice_url": "",
            "llm_enabled": "on",
        },
    )
    assert resp.status_code == 302
    admin.org.refresh_from_db()
    assert admin.org.setting("retention_days") == 90
    assert admin.org.setting("pii_redaction") is False


def test_simulate_inbound_email_command(mailbox, tmp_path, django_capture_on_commit_callbacks):
    from django.core.management import call_command

    cv = tmp_path / "cv.pdf"
    cv.write_bytes(files.make_pdf())
    with django_capture_on_commit_callbacks(execute=True):
        call_command(
            "simulate_inbound_email", "--to", mailbox.address, "--from", "jane@acme-hr.com", str(cv)
        )
    m = InboundMessage.all_objects.get()
    assert (m.status, m.attachments_accepted) == ("accepted", 1)
    assert Document.all_objects.get().source == "email_forward"
