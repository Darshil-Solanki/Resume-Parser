import pytest

from apps.core.logging import scrub_pii

pytestmark = pytest.mark.django_db


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_readyz_checks_dependencies(client):
    body = client.get("/readyz").json()
    assert body["checks"]["database"] == "ok"
    assert body["status"] == "ok"


def test_request_id_generated_and_echoed(client):
    assert len(client.get("/healthz")["X-Request-ID"]) == 32
    assert (
        client.get("/healthz", HTTP_X_REQUEST_ID="abcd-1234-efgh")["X-Request-ID"]
        == "abcd-1234-efgh"
    )


def test_request_id_rejects_garbage(client):
    assert client.get("/healthz", HTTP_X_REQUEST_ID="<script>")["X-Request-ID"] != "<script>"


def test_security_headers(client):
    resp = client.get("/accounts/login/")
    assert "default-src 'self'" in resp["Content-Security-Policy"]
    assert resp["X-Frame-Options"] == "DENY"
    assert resp["X-Content-Type-Options"] == "nosniff"


def test_pii_scrubber():
    out = scrub_pii(
        None,
        "info",
        {
            "event": "mail from jane.doe@example.com at +1 (555) 123-4567",
            "password": "hunter2",
            "nested": {"token": "abc", "note": "call 020 7946 0958"},
        },
    )
    assert out["event"] == "mail from [email] at [phone]"
    assert out["password"] == "[redacted]"
    assert out["nested"] == {"token": "[redacted]", "note": "call [phone]"}
