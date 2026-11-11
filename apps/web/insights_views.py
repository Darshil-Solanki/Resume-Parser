"""Read-only insight pages: AI evaluation reports and the organization's usage panel."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db.models import Count, Sum
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from apps.accounts.permissions import Action
from apps.core.logging import get_logger
from apps.core.types import OrgRequest
from apps.web.decorators import org_required

log = get_logger(__name__)

# Fixed file names written by the eval_* management commands (never user input).
REPORT_FILES = {
    "parsing": "parsing_synthetic_v1_rules.json",
    "search": "search_ranking_v1.json",
    "ranking": "ranking_v1.json",
}


def _reports_dir() -> Path:
    return Path(settings.BASE_DIR) / "evals" / "reports"


def load_reports() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, name in REPORT_FILES.items():
        path = _reports_dir() / name
        try:
            data = json.loads(path.read_text())
            data["updated_at"] = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            out[key] = data
        except FileNotFoundError:
            out[key] = None
        except (OSError, ValueError) as exc:
            log.warning("insights.report_unreadable", report=name, error=str(exc))
            out[key] = None
    return out


@org_required(Action.BIAS_REPORT_VIEW)
def ai_evaluation(request: OrgRequest) -> HttpResponse:
    from apps.matching.models import MatchFeedback, MatchResult

    reports = load_reports()
    search_rows = []
    if reports["search"]:
        for mode, label in [
            ("keyword", "Keyword"),
            ("semantic", "Semantic"),
            ("hybrid", "Hybrid"),
            ("hybrid_rerank", "Hybrid + re-rank"),
        ]:
            if mode in reports["search"].get("results", {}):
                search_rows.append((label, reports["search"]["results"][mode]))
    org = request.organization
    results = MatchResult.objects.for_org(org)
    feedback = (
        MatchFeedback.objects.for_org(org).values("label").annotate(n=Count("id")).order_by("label")
    )
    live = {
        "results": results.count(),
        "ai_status": list(
            results.values("ai_status").annotate(n=Count("id")).order_by("ai_status")
        ),
        "flagged": results.exclude(flags=[]).count(),
        "feedback": list(feedback),
    }
    return render(
        request,
        "web/insights/ai_evaluation.html",
        {"reports": reports, "search_rows": search_rows, "live": live},
    )


@org_required(Action.ORG_SETTINGS_MANAGE)
def usage(request: OrgRequest) -> HttpResponse:
    from apps.ai.clients import quota_remaining
    from apps.ai.models import LLMUsage
    from apps.core.models import OutboxEvent
    from apps.documents.models import Document

    org = request.organization
    now = timezone.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    calls = LLMUsage.objects.filter(org_id=org.pk)
    by_feature = (
        calls.filter(created_at__gte=now - timedelta(days=30))
        .values("feature", "outcome")
        .annotate(n=Count("id"), tokens_in=Sum("tokens_in"), tokens_out=Sum("tokens_out"))
        .order_by("feature", "outcome")
    )
    pending = OutboxEvent.objects.filter(org_id=org.pk, processed_at__isnull=True)
    oldest = pending.order_by("created_at").values_list("created_at", flat=True).first()
    context = {
        "llm_enabled": bool(settings.GEMINI_API_KEY),
        "calls_today": calls.filter(created_at__gte=today).count(),
        "calls_30d": calls.filter(created_at__gte=now - timedelta(days=30)).count(),
        "by_feature": list(by_feature),
        "quota_left": quota_remaining(org.pk),
        "org_daily_limit": settings.LLM_ORG_DAILY_LIMIT,
        "global_daily_limit": settings.LLM_GLOBAL_RPD,
        "global_rpm": settings.LLM_GLOBAL_RPM,
        "documents": list(
            Document.objects.for_org(org).values("state").annotate(n=Count("id")).order_by("state")
        ),
        "outbox_pending": pending.count(),
        "outbox_failing": pending.filter(attempts__gt=0).count(),
        "outbox_lag": (now - oldest) if oldest else None,
        "queues": _queue_depths(),
    }
    return render(request, "web/settings/usage.html", context)


def _queue_depths() -> list[tuple[str, int]] | None:
    """Celery queue lengths from the Redis broker (server-wide), or None if unreachable."""
    try:
        import redis

        from config.celery import QUEUES

        r = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=1)
        return [(q, int(r.llen(q))) for q in QUEUES]  # type: ignore[arg-type]
    except Exception as exc:  # broker down: the page still renders
        log.warning("insights.broker_unavailable", error=str(exc))
        return None
