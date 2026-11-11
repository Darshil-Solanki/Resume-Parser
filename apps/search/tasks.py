from datetime import timedelta

import structlog
from celery import shared_task
from django.db import transaction
from django.utils import timezone

from apps.candidates.models import Candidate
from apps.core.models import OutboxEvent
from apps.search.vector import VectorStoreUnavailableError, get_repository

log = structlog.get_logger(__name__)
MAX_ATTEMPTS = 10


@shared_task(name="search.relay_outbox")
def relay_outbox(batch: int = 50) -> int:
    """Deliver pending outbox events to Qdrant. Safe to run concurrently (SKIP LOCKED);
    failures back off exponentially per event. Postgres stays the source of truth."""
    repo = get_repository()
    done = 0
    with transaction.atomic():
        events = list(
            OutboxEvent.objects.select_for_update(skip_locked=True)
            .filter(
                processed_at__isnull=True,
                available_at__lte=timezone.now(),
                attempts__lt=MAX_ATTEMPTS,
            )
            .order_by("id")[:batch]
        )
        latest: dict[tuple[str, str], OutboxEvent] = {}
        for e in events:  # collapse repeated events for the same candidate
            latest[(str(e.aggregate_id), e.event_type)] = e
        for e in events:
            if latest.get((str(e.aggregate_id), e.event_type)) is not e:
                e.processed_at = timezone.now()
                e.save(update_fields=["processed_at"])
                continue
            try:
                if e.event_type == "upsert":
                    c = Candidate.objects.unscoped().filter(pk=e.aggregate_id).first()
                    if c is None or c.status != Candidate.Status.ACTIVE:
                        repo.delete_candidate(e.org_id, e.aggregate_id)
                    else:
                        repo.upsert_candidate(c)
                elif e.event_type == "delete":
                    repo.delete_candidate(e.org_id, e.aggregate_id)
                e.processed_at = timezone.now()
                done += 1
            except VectorStoreUnavailableError as exc:
                e.attempts += 1
                e.last_error = str(exc)[:500]
                e.available_at = timezone.now() + timedelta(seconds=min(600, 5 * 2**e.attempts))
                log.warning("outbox.delivery_failed", event_id=e.pk, attempts=e.attempts)
            e.save(update_fields=["processed_at", "attempts", "last_error", "available_at"])
    return done


def outbox_lag_seconds() -> float:
    oldest = (
        OutboxEvent.objects.filter(processed_at__isnull=True)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    return (timezone.now() - oldest).total_seconds() if oldest else 0.0
