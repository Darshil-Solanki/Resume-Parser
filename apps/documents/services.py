"""Document intake, storage, download and deletion."""

import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core import signing
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import Organization, User
from apps.compliance.services import record_event
from apps.core import crypto
from apps.documents.models import (
    TERMINAL_STATES,
    Document,
    DocumentSource,
    DocumentState,
    LegalBasis,
)
from apps.ingestion.errors import ERROR_MESSAGES, ErrorCode, PipelineError
from apps.parsing.filetypes import detect, sanitize_filename

DOWNLOAD_URL_MAX_AGE = 300
_DOWNLOAD_SALT = "documents.download"


class BackpressureError(Exception):
    """The organization has too many documents in flight."""


@dataclass
class IntakeResult:
    filename: str
    document: Document | None = None
    duplicate_of: Document | None = None
    error_code: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.document is not None


def _storage():  # type: ignore[no-untyped-def]
    return storages["documents"]


def read_blob(doc: Document) -> bytes:
    with _storage().open(doc.storage_key, "rb") as fh:
        ciphertext = fh.read()
    return crypto.decrypt_file(
        ciphertext, wrapped_dek=doc.wrapped_dek, key_id=doc.key_id, aad=str(doc.pk)
    )


def pending_count(org: Organization) -> int:
    return Document.objects.for_org(org).exclude(state__in=TERMINAL_STATES).count()


def _read_upload(upload: UploadedFile | Any) -> bytes:
    if hasattr(upload, "chunks"):
        return b"".join(upload.chunks())
    return bytes(upload.read())


def ingest_file(
    *,
    org: Organization,
    filename: str,
    data: bytes,
    legal_basis: str,
    source: str = DocumentSource.UPLOAD,
    uploaded_by: User | None = None,
    source_message_id: uuid.UUID | None = None,
    request: Any = None,
) -> IntakeResult:
    """Validate one file synchronously, encrypt + store it and enqueue processing."""
    name = sanitize_filename(filename)
    result = IntakeResult(filename=name)
    try:
        if legal_basis not in LegalBasis.values:
            raise ValueError("A legal basis is required.")
        if not data:
            raise PipelineError(ErrorCode.EMPTY_FILE)
        if len(data) > settings.UPLOAD_MAX_BYTES:
            raise PipelineError(ErrorCode.TOO_LARGE, f"{len(data)} bytes")
        kind = detect(name, data[:8192])
    except PipelineError as exc:
        result.error_code, result.error = exc.code, ERROR_MESSAGES.get(exc.code, str(exc))
        return result
    except ValueError as exc:
        result.error_code, result.error = "invalid", str(exc)
        return result

    digest = hashlib.sha256(data).hexdigest()
    existing = Document.objects.for_org(org).filter(sha256=digest).first()
    if existing is not None:
        result.duplicate_of = existing
        result.error_code, result.error = "duplicate", "Identical file already uploaded."
        return result

    doc_id = uuid.uuid4()
    sealed = crypto.encrypt_file(data, aad=str(doc_id))
    key = f"org/{org.pk}/docs/{doc_id}"
    stored_key = _storage().save(key, ContentFile(sealed.ciphertext))
    try:
        with transaction.atomic():
            doc = Document.all_objects.create(
                id=doc_id,
                org=org,
                source=source,
                source_message_id=source_message_id,
                legal_basis=legal_basis,
                original_filename=name,
                mime_type=kind.mime,
                size_bytes=len(data),
                sha256=digest,
                storage_key=stored_key,
                wrapped_dek=sealed.wrapped_dek,
                key_id=sealed.key_id,
                uploaded_by=uploaded_by,
                flags={"kind": kind.kind},
            )
            record_event(
                org=org,
                actor=uploaded_by,
                action="document.uploaded",
                target=doc,
                request=request,
                metadata={"source": source, "size": len(data)},
            )
            transaction.on_commit(lambda: _enqueue(doc.pk))
    except IntegrityError:  # concurrent identical upload won the race
        _storage().delete(stored_key)
        result.duplicate_of = Document.objects.for_org(org).filter(sha256=digest).first()
        result.error_code, result.error = "duplicate", "Identical file already uploaded."
        return result
    result.document = doc
    return result


def ingest_uploads(
    *,
    org: Organization,
    uploads: Iterable[UploadedFile],
    legal_basis: str,
    user: User | None,
    request: Any = None,
) -> list[IntakeResult]:
    uploads = list(uploads)
    if len(uploads) > settings.UPLOAD_MAX_FILES:
        raise ValueError(f"At most {settings.UPLOAD_MAX_FILES} files per upload.")
    if pending_count(org) + len(uploads) > settings.UPLOAD_MAX_PENDING_PER_ORG:
        raise BackpressureError("Too many documents are processing. Try again shortly.")
    results = []
    for u in uploads:
        size = getattr(u, "size", None)
        if size is not None and size > settings.UPLOAD_MAX_BYTES:
            # Never read an oversized upload into memory.
            results.append(
                IntakeResult(
                    filename=sanitize_filename(u.name or "document"),
                    error_code=ErrorCode.TOO_LARGE,
                    error=ERROR_MESSAGES.get(ErrorCode.TOO_LARGE, "File too large."),
                )
            )
            continue
        results.append(
            ingest_file(
                org=org,
                filename=u.name or "document",
                data=_read_upload(u),
                legal_basis=legal_basis,
                uploaded_by=user,
                request=request,
            )
        )
    return results


def _enqueue(document_id: uuid.UUID) -> None:
    from apps.ingestion.tasks import validate_task

    validate_task.delay(str(document_id))


@transaction.atomic
def reprocess(doc: Document, *, actor: User | None, request: Any = None) -> Document:
    from apps.ingestion.state import transition

    if doc.state not in {DocumentState.FAILED, DocumentState.READY, DocumentState.NEEDS_REVIEW}:
        raise ValueError("Only failed or finished documents can be reprocessed.")
    transition(doc, DocumentState.RECEIVED, error_code="", error_detail="", attempts=0)
    record_event(
        org=doc.org_id, actor=actor, action="document.reprocess", target=doc, request=request
    )
    transaction.on_commit(lambda: _enqueue(doc.pk))
    return doc


@transaction.atomic
def delete_document(
    doc: Document, *, actor: User | None, reason: str = "user_request", request: Any = None
) -> None:
    """Crypto-shred (destroy the wrapped DEK), delete the blob and the row."""
    Document.objects.for_org(doc.org_id).filter(pk=doc.pk).update(wrapped_dek="")
    storage_key = doc.storage_key
    record_event(
        org=doc.org_id,
        actor=actor,
        action="document.deleted",
        target=doc,
        request=request,
        metadata={"reason": reason},
    )
    doc.delete()
    transaction.on_commit(lambda: _storage().delete(storage_key))


# --- signed, short-lived download links -------------------------------------------------------


def download_token(doc: Document, user: User) -> str:
    return signing.dumps({"d": str(doc.pk), "u": str(user.pk)}, salt=_DOWNLOAD_SALT)


def verify_download_token(token: str, user: User) -> str:
    """Returns the document id, or raises ``signing.BadSignature``."""
    payload = signing.loads(token, salt=_DOWNLOAD_SALT, max_age=DOWNLOAD_URL_MAX_AGE)
    if payload.get("u") != str(user.pk):
        raise signing.BadSignature("token issued to another user")
    return str(payload["d"])


DOWNLOAD_SPIKE_PER_HOUR = 50


def record_download(doc: Document, user: User, request: Any = None) -> None:
    """Audit every download; flag bulk exfiltration patterns (insider threat)."""
    from django.core.cache import cache

    from apps.core.cache import CACHE_ERRORS

    key = f"downloads:{user.pk}:{timezone.now():%Y%m%d%H}"
    try:
        cache.add(key, 0, timeout=3700)
        count = cache.incr(key)
    except CACHE_ERRORS:  # cache down: the download is still audited below
        count = 0
    if count == DOWNLOAD_SPIKE_PER_HOUR:
        record_event(
            org=doc.org_id,
            actor=user,
            action="security.download_spike",
            request=request,
            metadata={"downloads_this_hour": count},
        )
    record_event(
        org=doc.org_id,
        actor=user,
        action="document.downloaded",
        target=doc,
        request=request,
        metadata={"at": timezone.now().isoformat()},
    )
