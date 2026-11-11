"""Pipeline stages. Each stage takes a document in its expected input state, does one unit of
work and transitions it. Stages are idempotent: a document not in the expected state is
skipped (duplicate delivery, or another worker got there first)."""

from collections.abc import Callable
from dataclasses import dataclass

from django.db import transaction

from apps.documents.models import Document, DocumentState, ExtractedText
from apps.ingestion.errors import ErrorCode, PermanentError, TransientError
from apps.ingestion.scanner import scan_bytes
from apps.ingestion.state import transition
from apps.parsing import extract as extraction

S = DocumentState


class StageSkippedError(Exception):
    """Document is not in this stage's input state."""


def _read(doc: Document) -> bytes:
    from apps.documents.services import read_blob

    try:
        return read_blob(doc)
    except OSError as exc:
        raise TransientError(ErrorCode.STORAGE_UNAVAILABLE, str(exc)) from exc


def validate_stage(doc: Document) -> None:
    data = _read(doc)
    scan = scan_bytes(data)
    if not scan.clean:
        raise PermanentError(ErrorCode.MALWARE_DETECTED, scan.signature)
    flags = {
        **doc.flags,
        "malware_scanned": scan.scanned,
        **extraction.validate(doc.flags.get("kind", ""), data),
    }
    transition(doc, S.VALIDATED, flags=flags)


def extract_stage(doc: Document) -> None:
    data = _read(doc)
    result = extraction.extract(doc.flags.get("kind", ""), data)
    with transaction.atomic():
        ExtractedText.all_objects.update_or_create(
            document=doc,
            defaults={
                "org_id": doc.org_id,
                "text": result.text,
                "page_count": result.page_count,
                "method": result.method,
                "language": str(result.flags.get("language", "unknown")),
                "char_count": len(result.text),
                "simhash": extraction.simhash(result.text),
                "page_spans": result.page_spans,
                "flags": {k: v for k, v in result.flags.items() if k != "language"},
            },
        )
        transition(
            doc,
            S.TEXT_EXTRACTED,
            flags={**doc.flags, **result.flags, "page_count": result.page_count},
        )


def parse_stage(doc: Document) -> None:
    from apps.parsing.services import parse_document

    parse_document(doc)
    transition(doc, S.PARSED)


def index_stage(doc: Document) -> None:
    """Link/create the candidate, write search projections (outbox), finish the document."""
    from apps.candidates.services import upsert_from_document

    with transaction.atomic():
        _, needs_review = upsert_from_document(doc)
        transition(doc, S.INDEXED)
    transition(doc, S.NEEDS_REVIEW if needs_review else S.READY)


@dataclass(frozen=True)
class Stage:
    name: str
    input_state: str
    run: Callable[[Document], None]
    next_task: str | None  # stage name


STAGES: dict[str, Stage] = {
    "validate": Stage("validate", S.RECEIVED, validate_stage, "extract"),
    "extract": Stage("extract", S.VALIDATED, extract_stage, "parse"),
    "parse": Stage("parse", S.TEXT_EXTRACTED, parse_stage, "index"),
    "index": Stage("index", S.PARSED, index_stage, None),
}

# State -> stage that resumes it (used by the reaper).
RESUME_STAGE = {stage.input_state: name for name, stage in STAGES.items()}
