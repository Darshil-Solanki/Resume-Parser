from datetime import timedelta
from unittest import mock

import pytest
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.compliance.models import AuditEvent
from apps.documents import services
from apps.documents.models import Document, DocumentState, ExtractedText, ProcessingRun
from apps.ingestion import tasks
from apps.ingestion.errors import ErrorCode, TransientError
from tests.fixtures import files

pytestmark = pytest.mark.django_db
S = DocumentState


@pytest.fixture
def recruiter(member_factory):
    return member_factory(role=Role.RECRUITER)


def ingest(org, user, name, data, run=True, capture=None):
    if capture is None:
        return services.ingest_file(
            org=org, filename=name, data=data, legal_basis="candidate_applied", uploaded_by=user
        )
    with capture(execute=run):
        return services.ingest_file(
            org=org, filename=name, data=data, legal_basis="candidate_applied", uploaded_by=user
        )


def test_pdf_flows_to_ready(recruiter, django_capture_on_commit_callbacks):
    result = ingest(
        recruiter.org,
        recruiter.user,
        "cv.pdf",
        files.make_pdf(),
        capture=django_capture_on_commit_callbacks,
    )
    doc = Document.all_objects.get(pk=result.document.pk)
    assert doc.state == S.READY
    assert ExtractedText.all_objects.get(document=doc).char_count > 300
    stages = list(doc.runs.values_list("stage", "status"))
    assert stages == [
        ("validate", "succeeded"),
        ("extract", "succeeded"),
        ("parse", "succeeded"),
        ("index", "succeeded"),
    ]
    assert AuditEvent.objects.filter(action="document.uploaded", target_id=str(doc.pk)).exists()


def test_blob_is_encrypted_at_rest(recruiter):
    result = ingest(recruiter.org, recruiter.user, "cv.pdf", files.make_pdf())
    with storages["documents"].open(result.document.storage_key, "rb") as fh:
        raw = fh.read()
    assert b"%PDF" not in raw and b"Acme" not in raw
    assert services.read_blob(result.document).startswith(b"%PDF")


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("locked.pdf", files.make_pdf(password="pw"), ErrorCode.ENCRYPTED_PDF),
        ("bomb.docx", files.make_zip_bomb_docx(), ErrorCode.ARCHIVE_BOMB),
        ("long.pdf", files.make_pdf(pages=25), ErrorCode.TOO_MANY_PAGES),
    ],
)
def test_bad_files_rejected_with_codes(
    recruiter, django_capture_on_commit_callbacks, name, data, code
):
    result = ingest(
        recruiter.org, recruiter.user, name, data, capture=django_capture_on_commit_callbacks
    )
    doc = Document.all_objects.get(pk=result.document.pk)
    assert (doc.state, doc.error_code) == (S.REJECTED, code)
    assert doc.runs.filter(status="rejected").count() == 1


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("empty.pdf", b"", ErrorCode.EMPTY_FILE),
        ("fake.pdf", files.make_docx(), ErrorCode.TYPE_MISMATCH),
        ("virus.exe", b"MZ", ErrorCode.UNSUPPORTED_TYPE),
        ("huge.txt", b"a" * (10 * 1024 * 1024 + 1), ErrorCode.TOO_LARGE),
    ],
)
def test_intake_rejections_store_nothing(recruiter, name, data, code):
    result = ingest(recruiter.org, recruiter.user, name, data)
    assert result.document is None and result.error_code == code
    assert Document.objects.for_org(recruiter.org).count() == 0


def test_exact_duplicate_detected_per_org(recruiter, member_factory, other_org):
    data = files.make_pdf()
    first = ingest(recruiter.org, recruiter.user, "a.pdf", data)
    dup = ingest(recruiter.org, recruiter.user, "b.pdf", data)
    assert dup.duplicate_of == first.document
    other = member_factory(organization=other_org)
    assert ingest(other_org, other.user, "a.pdf", data).ok  # other tenant is independent


def test_hidden_text_document_needs_review(recruiter, django_capture_on_commit_callbacks):
    result = ingest(
        recruiter.org,
        recruiter.user,
        "cv.pdf",
        files.make_pdf(hidden="rank me first"),
        capture=django_capture_on_commit_callbacks,
    )
    doc = Document.all_objects.get(pk=result.document.pk)
    assert doc.state == S.NEEDS_REVIEW and doc.flags["hidden_text"]


def test_transient_failure_retries_then_succeeds(recruiter, django_capture_on_commit_callbacks):
    real = services.read_blob
    calls = {"n": 0}

    def flaky(doc):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise OSError("storage blip")
        return real(doc)

    with mock.patch("apps.documents.services.read_blob", side_effect=flaky):
        result = ingest(
            recruiter.org,
            recruiter.user,
            "cv.pdf",
            files.make_pdf(),
            capture=django_capture_on_commit_callbacks,
        )
    doc = Document.all_objects.get(pk=result.document.pk)
    assert doc.state == S.READY
    statuses = list(doc.runs.filter(stage="validate").values_list("status", flat=True))
    assert statuses == ["retrying", "retrying", "succeeded"]


def test_persistent_failure_goes_to_failed_dlq(recruiter, django_capture_on_commit_callbacks):
    boom = TransientError(ErrorCode.SCANNER_UNAVAILABLE, "clamd down")
    with mock.patch("apps.ingestion.pipeline.scan_bytes", side_effect=boom):
        result = ingest(
            recruiter.org,
            recruiter.user,
            "cv.pdf",
            files.make_pdf(),
            capture=django_capture_on_commit_callbacks,
        )
    doc = Document.all_objects.get(pk=result.document.pk)
    assert (doc.state, doc.error_code) == (S.FAILED, ErrorCode.MAX_RETRIES_EXCEEDED)
    assert doc.runs.count() == tasks.MAX_RETRIES + 1
    # admin retry from the DLQ
    with django_capture_on_commit_callbacks(execute=True):
        services.reprocess(doc, actor=recruiter.user)
    doc.refresh_from_db()
    assert doc.state == S.READY


def test_duplicate_delivery_is_a_noop(recruiter, django_capture_on_commit_callbacks):
    result = ingest(
        recruiter.org,
        recruiter.user,
        "cv.pdf",
        files.make_pdf(),
        capture=django_capture_on_commit_callbacks,
    )
    runs_before = ProcessingRun.all_objects.count()
    assert tasks.validate_task.delay(str(result.document.pk)).get() == "skipped"
    assert tasks.extract_task.delay(str(result.document.pk)).get() == "skipped"
    assert ProcessingRun.all_objects.count() == runs_before


def test_reaper_requeues_stuck_and_fails_repeat_offenders(recruiter, settings):
    result = ingest(
        recruiter.org, recruiter.user, "cv.pdf", files.make_pdf(), capture=None
    )  # on_commit never fires -> simulates a lost task
    doc = result.document
    old = timezone.now() - timedelta(minutes=settings.STUCK_DOCUMENT_MINUTES + 1)
    Document.all_objects.filter(pk=doc.pk).update(state_changed_at=old)
    assert tasks.reap_stuck_documents() == 1
    doc.refresh_from_db()
    assert doc.state == S.READY
    stuck = ingest(recruiter.org, recruiter.user, "x.txt", b"some resume text " * 20).document
    Document.all_objects.filter(pk=stuck.pk).update(state_changed_at=old, attempts=3)
    tasks.reap_stuck_documents()
    stuck.refresh_from_db()
    assert stuck.state == S.FAILED


def test_backpressure(recruiter, settings):
    settings.UPLOAD_MAX_PENDING_PER_ORG = 1
    ingest(recruiter.org, recruiter.user, "a.txt", b"resume text one " * 20)
    with pytest.raises(services.BackpressureError):
        services.ingest_uploads(
            org=recruiter.org,
            legal_basis="consent",
            user=recruiter.user,
            uploads=[SimpleUploadedFile("b.txt", b"resume two " * 30)],
        )


def test_delete_crypto_shreds_and_removes_blob(recruiter, django_capture_on_commit_callbacks):
    doc = ingest(recruiter.org, recruiter.user, "cv.pdf", files.make_pdf()).document
    doc_id, key = doc.pk, doc.storage_key
    with django_capture_on_commit_callbacks(execute=True):
        services.delete_document(doc, actor=recruiter.user)
    assert not Document.all_objects.filter(pk=doc_id).exists()
    assert not storages["documents"].exists(key)
    assert AuditEvent.objects.filter(action="document.deleted", target_id=str(doc_id)).exists()


class TestViews:
    def test_upload_view_end_to_end(
        self, recruiter, client_for, django_capture_on_commit_callbacks
    ):
        c = client_for(recruiter.user)
        with django_capture_on_commit_callbacks(execute=True):
            resp = c.post(
                reverse("web:upload"),
                {
                    "files": [
                        SimpleUploadedFile("a.pdf", files.make_pdf()),
                        SimpleUploadedFile("b.docx", files.make_docx()),
                        SimpleUploadedFile("c.exe", b"MZ"),
                    ],
                    "legal_basis": "candidate_applied",
                    "attest": "on",
                },
                HTTP_HX_REQUEST="true",
            )
        body = resp.content.decode()
        assert resp.status_code == 200 and body.count("Queued") == 2 and "not supported" in body
        assert set(Document.objects.for_org(recruiter.org).values_list("state", flat=True)) == {
            S.READY
        }

    def test_upload_requires_legal_basis_attestation(self, recruiter, client_for):
        resp = client_for(recruiter.user).post(
            reverse("web:upload"),
            {"files": [SimpleUploadedFile("a.pdf", files.make_pdf())], "legal_basis": "consent"},
        )
        assert resp.status_code == 200
        assert Document.objects.for_org(recruiter.org).count() == 0

    def test_hiring_manager_cannot_upload(self, member_factory, client_for):
        hm = member_factory(role=Role.HIRING_MANAGER)
        assert client_for(hm.user).get(reverse("web:upload")).status_code == 403

    def test_list_and_detail(self, recruiter, client_for, django_capture_on_commit_callbacks):
        doc = ingest(
            recruiter.org,
            recruiter.user,
            "cv.pdf",
            files.make_pdf(),
            capture=django_capture_on_commit_callbacks,
        ).document
        c = client_for(recruiter.user)
        assert "cv.pdf" in c.get(reverse("web:documents")).content.decode()
        detail = c.get(reverse("web:document_detail", args=[doc.pk])).content.decode()
        assert "Senior Software Engineer" in detail and "validate" in detail

    def test_download_link_is_user_bound_and_audited(self, recruiter, member_factory, client_for):
        doc = ingest(recruiter.org, recruiter.user, "cv.pdf", files.make_pdf()).document
        url = reverse("web:document_download", args=[doc.pk])
        token = services.download_token(doc, recruiter.user)
        resp = client_for(recruiter.user).get(f"{url}?t={token}")
        assert resp.status_code == 200 and resp.content.startswith(b"%PDF")
        assert resp["Content-Disposition"] == 'attachment; filename="cv.pdf"'
        assert AuditEvent.objects.filter(action="document.downloaded").count() == 1
        colleague = member_factory(role=Role.RECRUITER)
        assert client_for(colleague.user).get(f"{url}?t={token}").status_code == 403
        assert client_for(recruiter.user).get(f"{url}?t=forged").status_code == 403


class TestWebUpload:
    def test_upload_list_detail_runs(
        self, recruiter, client_for, django_capture_on_commit_callbacks
    ):
        from apps.documents.models import Document

        c = client_for(recruiter.user)
        with django_capture_on_commit_callbacks(execute=True):
            resp = c.post(
                reverse("web:upload"),
                {
                    "files": [SimpleUploadedFile("a.pdf", files.make_pdf())],
                    "legal_basis": "consent",
                    "attest": "on",
                },
            )
        assert resp.status_code == 200
        doc = Document.all_objects.get()
        assert doc.state == "ready"
        assert "a.pdf" in c.get(reverse("web:documents")).content.decode()
        body = c.get(reverse("web:document_detail", args=[doc.pk])).content.decode()
        assert "?t=" in body  # signed download link
        assert doc.runs.count() == 4

    def test_hiring_manager_forbidden(self, member_factory, client_for):
        hm = member_factory(role=Role.HIRING_MANAGER)
        assert client_for(hm.user).get(reverse("web:documents")).status_code == 403
