"""Prometheus metrics, computed at scrape time from the source of truth (no per-process
counters to aggregate across gunicorn workers).

Optional: /metrics returns 404 unless METRICS_ENABLED=true. nginx does not route it publicly,
and METRICS_TOKEN (bearer) is required when set."""

import hmac
from collections.abc import Iterator
from datetime import timedelta

from django.conf import settings
from django.db.models import Count
from django.http import Http404, HttpRequest, HttpResponse
from django.utils import timezone
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from apps.core.logging import get_logger
from config.celery import QUEUES

log = get_logger(__name__)


class AppCollector(Collector):
    def collect(self) -> Iterator[GaugeMetricFamily]:
        from apps.ai.models import LLMUsage
        from apps.core.models import OutboxEvent
        from apps.documents.models import Document
        from apps.matching.models import MatchResult

        docs = GaugeMetricFamily("ri_documents", "Documents by state", labels=["state"])
        for row in Document.objects.unscoped().values("state").annotate(n=Count("id")):
            docs.add_metric([row["state"]], row["n"])
        yield docs

        lag = GaugeMetricFamily("ri_outbox_lag_seconds", "Age of oldest undelivered outbox event")
        oldest = (
            OutboxEvent.objects.filter(processed_at__isnull=True)
            .order_by("created_at")
            .values_list("created_at", flat=True)
            .first()
        )
        lag.add_metric([], (timezone.now() - oldest).total_seconds() if oldest else 0.0)
        yield lag
        pending = GaugeMetricFamily("ri_outbox_pending", "Undelivered outbox events")
        pending.add_metric([], OutboxEvent.objects.filter(processed_at__isnull=True).count())
        yield pending

        llm = GaugeMetricFamily(
            "ri_llm_calls_last_hour", "LLM calls in the last hour", labels=["feature", "outcome"]
        )
        since = timezone.now() - timedelta(hours=1)
        for row in (
            LLMUsage.objects.filter(created_at__gte=since)
            .values("feature", "outcome")
            .annotate(n=Count("id"))
        ):
            llm.add_metric([row["feature"], row["outcome"]], row["n"])
        yield llm

        ai = GaugeMetricFamily(
            "ri_match_results_ai_status", "Match results by AI status", labels=["status"]
        )
        for row in MatchResult.objects.unscoped().values("ai_status").annotate(n=Count("id")):
            ai.add_metric([row["ai_status"]], row["n"])
        yield ai

        queues = GaugeMetricFamily("ri_queue_depth", "Celery queue depth", labels=["queue"])
        try:
            import redis

            r = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=2)
            for q in QUEUES:
                queues.add_metric([q], float(r.llen(q)))  # type: ignore[arg-type]
        except Exception as exc:  # broker down: report nothing rather than fail the scrape
            log.warning("metrics.broker_unavailable", error=str(exc))
        yield queues


_registry = CollectorRegistry()
_registry.register(AppCollector())


def metrics_view(request: HttpRequest) -> HttpResponse:
    if not settings.METRICS_ENABLED:
        raise Http404
    token = settings.METRICS_TOKEN
    if token and not hmac.compare_digest(
        request.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()
    ):
        return HttpResponse(status=401)
    return HttpResponse(generate_latest(_registry), content_type="text/plain; version=0.0.4")
