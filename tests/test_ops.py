import base64

import pytest
from django.core.management import call_command

from apps.core import crypto
from apps.documents import services
from apps.documents.models import Document
from tests.fixtures import files

pytestmark = pytest.mark.django_db


def test_metrics_endpoint(client, org, settings):
    services.ingest_file(org=org, filename="a.pdf", data=files.make_pdf(), legal_basis="consent")
    body = client.get("/metrics").content.decode()
    assert 'ri_documents{state="received"} 1.0' in body
    assert "ri_outbox_lag_seconds" in body
    settings.METRICS_TOKEN = "s3cret"
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", HTTP_AUTHORIZATION="Bearer s3cret").status_code == 200


def test_kek_rotation_rewraps_and_files_stay_readable(org, settings, capsys):
    doc = services.ingest_file(
        org=org, filename="a.pdf", data=files.make_pdf(), legal_basis="consent"
    ).document
    settings.DOCUMENT_KEKS += ",k2:" + base64.urlsafe_b64encode(b"\x07" * 32).decode()
    settings.DOCUMENT_ACTIVE_KEK = "k2"
    crypto.reset_key_cache()
    try:
        call_command("rotate_kek")
        assert "0 remaining" in capsys.readouterr().out
        doc = Document.all_objects.get(pk=doc.pk)
        assert doc.key_id == "k2"
        assert services.read_blob(doc).startswith(b"%PDF")
    finally:
        crypto.reset_key_cache()


def test_metrics_disabled_by_default_returns_404(client, settings):
    settings.METRICS_ENABLED = False
    assert client.get("/metrics").status_code == 404
