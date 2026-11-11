from celery import shared_task

from apps.matching.models import MatchResult, MatchRun


@shared_task(name="matching.run", acks_late=True, soft_time_limit=1800, time_limit=1900)
def run_match_task(run_id: str) -> str:
    from apps.matching.services import run_match

    return run_match(run_id).status


@shared_task(name="matching.resume_pending")
def resume_pending_runs(limit: int = 5) -> int:
    """Finish AI scoring for runs that ran out of quota (beat, hourly)."""
    from apps.matching.services import resume_ai

    run_ids = (
        MatchResult.objects.unscoped()
        .filter(ai_status=MatchResult.AIStatus.PENDING)
        .values_list("run_id", flat=True)
        .distinct()[:limit]
    )
    n = 0
    for run in MatchRun.objects.unscoped().filter(pk__in=list(run_ids)).select_related("org"):
        resume_ai(run)
        n += 1
    return n
