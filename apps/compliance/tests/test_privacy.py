import io
import json
import zipfile
from datetime import timedelta

import pytest
from django.core import mail
from django.core.files.storage import storages
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.candidates.models import Candidate, Experience
from apps.compliance import privacy
from apps.compliance.models import AuditEvent, DataSubjectRequest, SuppressionEntry
from apps.documents import services as doc_services
from apps.documents.models import Document, DocumentState
from apps.search.vector import get_repository
from tests.fixtures import files

pytestmark = pytest.mark.django_db


@pytest.fixture
def candidate(org, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        r = doc_services.ingest_file(
            org=org, filename="cv.pdf", data=files.make_pdf(), legal_basis="consent"
        )
    r.document.refresh_from_db()
    return Candidate.all_objects.get(pk=r.document.candidate_id)


def vector_count(c):
    return get_repository().count_candidate(c.pk)


@pytest.fixture(params=["qdrant", "sqlite"])
def vector_backend(request, settings):
    settings.VECTOR_BACKEND = request.param
    return request.param


def test_erasure_removes_every_store_and_verifies(vector_backend, candidate, member_factory):
    auditor = member_factory(role=Role.AUDITOR)
    doc = Document.all_objects.get(candidate=candidate)
    key = doc.storage_key
    assert vector_count(candidate) > 0 and storages["documents"].exists(key)
    req = privacy.open_request(candidate, kind="erasure", user=auditor.user)
    req = privacy.complete_erasure(req, actor=auditor.user)
    assert req.status == "completed"
    assert req.verification == {
        **req.verification,
        "candidate_row": True,
        "documents": True,
        "blobs": True,
        "vectors": True,
        "ok": True,
    }
    assert not Candidate.all_objects.filter(pk=candidate.pk).exists()
    assert not Experience.all_objects.filter(candidate_id=candidate.pk).exists()
    assert not storages["documents"].exists(key)
    assert vector_count(candidate) == 0
    assert SuppressionEntry.objects.filter(org_id=candidate.org_id).count() == 2  # email+phone
    assert AuditEvent.objects.filter(action="candidate.erased").exists()


def test_suppressed_person_is_not_reingested(candidate, org, django_capture_on_commit_callbacks):
    privacy.withdraw_consent(candidate, actor=None)
    with django_capture_on_commit_callbacks(execute=True):
        r = doc_services.ingest_file(
            org=org, filename="again.docx", data=files.make_docx(), legal_basis="consent"
        )
    r.document.refresh_from_db()
    assert (r.document.state, r.document.error_code) == (DocumentState.REJECTED, "suppressed")


def test_access_export_contains_everything(candidate):
    data = privacy.export_candidate(candidate, actor=None)
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = zf.namelist()
    assert {"profile.json", "processing.json", "ai_assessments.json", "audit_trail.json"} <= set(
        names
    )
    profile = json.loads(zf.read("profile.json"))
    assert profile["emails"] == ["jordan.rivera@example.com"]
    assert len(profile["experiences"]) == 2
    original = next(n for n in names if n.startswith("documents/"))
    assert zf.read(original).startswith(b"%PDF")


def test_retention_warns_then_purges(candidate, member_factory):
    member_factory(role=Role.ADMIN)
    Candidate.all_objects.filter(pk=candidate.pk).update(
        retention_until=timezone.now() + timedelta(days=5)
    )
    assert privacy.run_retention() == {"warned": 1, "purged": 0}
    assert len(mail.outbox) == 1
    assert privacy.run_retention() == {"warned": 0, "purged": 0}  # warns only once
    Candidate.all_objects.filter(pk=candidate.pk).update(
        retention_until=timezone.now() - timedelta(seconds=1)
    )
    assert privacy.run_retention()["purged"] == 1
    assert not Candidate.all_objects.filter(pk=candidate.pk).exists()
    assert not SuppressionEntry.objects.exists()  # retention != objection: may re-apply


def test_activity_extends_retention_and_clears_warning(candidate, member_factory):
    from apps.candidates.services import edit_field

    Candidate.all_objects.filter(pk=candidate.pk).update(
        retention_until=timezone.now() + timedelta(days=1), retention_warning_sent_at=timezone.now()
    )
    candidate.refresh_from_db()
    edit_field(candidate, field="headline", value="New", user=member_factory().user)
    candidate.refresh_from_db()
    assert candidate.retention_warning_sent_at is None
    assert candidate.retention_until > timezone.now() + timedelta(days=100)


class TestViews:
    def test_dsar_flow(self, candidate, member_factory, client_for):
        auditor = member_factory(role=Role.AUDITOR)
        c = client_for(auditor.user)
        body = c.get(reverse("web:dsar"), {"email": "JORDAN.RIVERA@example.com"}).content.decode()
        assert str(candidate.pk) in body
        resp = c.post(reverse("web:dsar_export", args=[candidate.pk]))
        assert resp["Content-Type"] == "application/zip"
        c.post(reverse("web:dsar_erase", args=[candidate.pk]), {"confirm": "nope"})
        assert Candidate.all_objects.filter(pk=candidate.pk).exists()
        c.post(reverse("web:dsar_erase", args=[candidate.pk]), {"confirm": "ERASE"})
        assert not Candidate.all_objects.filter(pk=candidate.pk).exists()
        assert DataSubjectRequest.objects.filter(kind="erasure", status="completed").exists()

    def test_recruiter_cannot_erase(self, candidate, member_factory, client_for):
        c = client_for(member_factory(role=Role.RECRUITER).user)
        assert (
            c.post(reverse("web:dsar_erase", args=[candidate.pk]), {"confirm": "ERASE"}).status_code
            == 403
        )

    def test_audit_verify_button(self, member_factory, client_for, org):
        auditor = member_factory(role=Role.AUDITOR)
        resp = client_for(auditor.user).post(reverse("web:audit_verify"), follow=True)
        assert "Audit chain intact" in resp.content.decode()


def test_download_spike_is_audited(candidate, member_factory, settings):
    from apps.documents import services

    services.DOWNLOAD_SPIKE_PER_HOUR = 3
    user = member_factory().user
    doc = Document.all_objects.get(candidate=candidate)
    for _ in range(4):
        services.record_download(doc, user)
    assert AuditEvent.objects.filter(action="security.download_spike").count() == 1
    services.DOWNLOAD_SPIKE_PER_HOUR = 50
