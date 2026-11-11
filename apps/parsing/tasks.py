import structlog
from celery import shared_task
from django.conf import settings

from apps.ai.clients import quota_remaining
from apps.documents.models import Document, DocumentState

log = structlog.get_logger(__name__)


@shared_task(name="ingestion.llm_backfill")
def llm_backfill(limit: int = 20) -> int:
    """Re-parse rules-only documents with the LLM once quota is available again.
    Keeps a reserve so interactive uploads are never starved. Human edits are preserved."""
    from apps.candidates.services import upsert_from_document
    from apps.parsing.services import parse_document

    reserve = settings.LLM_BACKFILL_RESERVE
    done = 0
    docs = (
        Document.objects.unscoped()
        .filter(
            flags__llm_pending=True, state__in=[DocumentState.READY, DocumentState.NEEDS_REVIEW]
        )
        .select_related("org")
        .order_by("created_at")[:limit]
    )
    for doc in docs:
        if quota_remaining(doc.org_id) <= reserve:
            break
        profile = parse_document(doc)
        if profile.get("llm_status") != "done":
            break  # provider still unavailable; try next cycle
        upsert_from_document(doc)
        done += 1
    if done:
        log.info("llm_backfill.done", count=done)
    return done
