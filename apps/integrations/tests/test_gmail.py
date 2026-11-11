import base64
from email.message import EmailMessage
from unittest import mock

import pytest
from django.urls import reverse

from apps.accounts.models import Role
from apps.compliance.models import AuditEvent
from apps.core import crypto
from apps.documents.models import Document
from apps.integrations import gmail
from apps.integrations.gmail_sync import disconnect, sync_connection
from apps.integrations.models import EmailConnection, InboundMessage
from tests.fixtures import files

pytestmark = pytest.mark.django_db
LABEL = "Label_42"


def raw_mail(name="cv.pdf"):
    m = EmailMessage()
    m["From"], m["Subject"] = "candidate@example.com", "Application"
    m.set_content("hi")
    m.add_attachment(files.make_pdf(), maintype="application", subtype="pdf", filename=name)
    return m.as_bytes()


class FakeGmail(gmail.GmailClient):
    def __init__(self, messages=None, history=None):
        self.access_token = None
        self.messages = messages or {}
        self.history = history
        self.revoked = []

    def exchange_code(self, code, verifier):
        assert verifier and code == "the-code"
        return gmail.Tokens("at", "rt-secret", " ".join(gmail.SCOPES))

    def refresh(self, refresh_token):
        assert refresh_token == "rt-secret"
        return "at"

    def profile(self):
        return {"emailAddress": "Recruiter@Gmail.com", "historyId": "1000"}

    def labels(self):
        return [
            {"id": LABEL, "name": "Resumes", "type": "user"},
            {"id": "INBOX", "name": "INBOX", "type": "system"},
        ]

    def message_ids(self, label_id, max_results=50):
        return list(self.messages)

    def added_since(self, history_id, label_id):
        if self.history is None:
            raise gmail.GmailError("not_found")
        return self.history, "1001"

    def raw_message(self, message_id):
        return self.messages[message_id]

    def revoke(self, token):
        self.revoked.append(token)


@pytest.fixture
def recruiter(member_factory, org):
    org.settings = {**org.settings, "gmail_enabled": True}
    org.save()
    return member_factory(role=Role.RECRUITER)


@pytest.fixture
def connection(recruiter):
    return EmailConnection.all_objects.create(
        org=recruiter.org,
        user=recruiter.user,
        account_email="r@gmail.com",
        refresh_token_ciphertext=crypto.encrypt_field("rt-secret"),
        label_id=LABEL,
        label_name="Resumes",
        status=EmailConnection.Status.ACTIVE,
    )


def test_oauth_flow_pkce_state_and_label(recruiter, client_for):
    c = client_for(recruiter.user)
    resp = c.post(reverse("web:gmail_connect"))
    assert resp.status_code == 302 and resp["Location"].startswith(gmail.AUTH_URL)
    assert "code_challenge_method=S256" in resp["Location"]
    assert "gmail.readonly" in resp["Location"]
    state = c.session["gmail_oauth"]["state"]
    with mock.patch("apps.web.gmail_views._client", return_value=FakeGmail()):
        bad = c.get(reverse("web:gmail_callback"), {"state": "forged", "code": "the-code"})
        assert bad["Location"] == reverse("web:gmail")
        assert not EmailConnection.all_objects.exists()
        c.post(reverse("web:gmail_connect"))
        state = c.session["gmail_oauth"]["state"]
        resp = c.get(reverse("web:gmail_callback"), {"state": state, "code": "the-code"})
        conn = EmailConnection.all_objects.get()
        assert resp["Location"] == reverse("web:gmail_label", args=[conn.pk])
        assert conn.account_email == "recruiter@gmail.com"
        assert "rt-secret" not in conn.refresh_token_ciphertext
        assert conn.status == "pending_label"
        c.post(reverse("web:gmail_label", args=[conn.pk]), {"label_id": "INBOX"})  # system label
        conn.refresh_from_db()
        assert conn.status == "pending_label"
        c.post(reverse("web:gmail_label", args=[conn.pk]), {"label_id": LABEL})
        conn.refresh_from_db()
        assert (conn.status, conn.label_name) == ("active", "Resumes")


def test_connect_blocked_until_admin_enables(member_factory, client_for):
    rec = member_factory(role=Role.RECRUITER)
    resp = client_for(rec.user).post(reverse("web:gmail_connect"))
    assert resp["Location"] == reverse("web:gmail")


def test_sync_imports_only_labelled_messages(connection, django_capture_on_commit_callbacks):
    client = FakeGmail(
        messages={"m1": (raw_mail(), [LABEL]), "m2": (raw_mail("other.pdf"), ["INBOX"])}
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert sync_connection(connection, client) == 1
    doc = Document.all_objects.get()
    assert (doc.source, doc.uploaded_by_id) == ("gmail", connection.user_id)
    assert InboundMessage.all_objects.get().provider == "gmail"
    connection.refresh_from_db()
    assert connection.history_id == "1000"
    # incremental sync via history; the same message is never imported twice
    client.history = ["m1"]
    assert sync_connection(connection, client) == 0
    connection.refresh_from_db()
    assert connection.history_id == "1001"


def test_disconnect_revokes_and_deletes_token(connection):
    client = FakeGmail()
    disconnect(connection, actor=connection.user, client=client)
    connection.refresh_from_db()
    assert client.revoked == ["rt-secret"]
    assert (connection.refresh_token_ciphertext, connection.status) == ("", "revoked")
    assert sync_connection(connection, client) == 0
    assert AuditEvent.objects.filter(action="integration.gmail_disconnected").exists()


def test_cannot_touch_someone_elses_connection(connection, member_factory, client_for):
    other = member_factory(role=Role.RECRUITER)
    resp = client_for(other.user).post(reverse("web:gmail_disconnect", args=[connection.pk]))
    assert resp.status_code == 404


def test_pkce_pair():
    verifier, challenge = gmail.pkce_pair()
    import hashlib

    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode()
    assert challenge == expected.rstrip("=") and len(verifier) >= 43
