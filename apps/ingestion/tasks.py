import random
import time
from datetime import timedelta
from typing import Any

import structlog
from celery import Task, shared_task
from django.conf import settings
from django.utils import timezone

from apps.compliance.services import record_event
from apps.documents.models import TERMINAL_STATES, Document, DocumentState, ProcessingRun
from apps.ingestion.errors import ErrorCode, PermanentError, TransientError
from apps.ingestion.pipeline import RESUME_STAGE, STAGES, Stage
from apps.ingestion.state import transition

log = structlog.get_logger(__name__)
MAX_RETRIES = 5
MAX_REAPS = 3


def backoff_seconds(retries: int) -> int:
    """Exponential backoff with full jitter: base 10 s, capped at 10 min."""
    return random.randint(1, min(600, 10 * 2**retries))  # noqa: S311  # nosec B311 - jitter, not crypto


def _finish(run: ProcessingRun, status: str, started: float, **fields: Any) -> None:
    run.status = status
    run.finished_at = timezone.now()
    run.duration_ms = int((time.monotonic() - started) * 1000)
    for k, v in fields.items():
        setattr(run, k, v)
    run.save()


def run_stage(task: Task, stage: Stage, document_id: str) -> str:
    doc = Document.objects.unscoped().filter(pk=document_id).first()
    if doc is None:
        return "missing"
    structlog.contextvars.bind_contextvars(
        document_id=document_id, stage=stage.name, org_id=str(doc.org_id)
    )
    if doc.state != stage.input_state:
        log.info("stage.skipped", state=doc.state)
        return "skipped"

    attempt = task.request.retries + 1
    run = ProcessingRun.all_objects.create(
        org_id=doc.org_id,
        document=doc,
        stage=stage.name,
        status=ProcessingRun.Status.STARTED,
        attempt=attempt,
        pipeline_version=settings.PIPELINE_VERSION,
    )
    started = time.monotonic()
    try:
        stage.run(doc)
    except PermanentError as exc:
        _finish(
            run,
            ProcessingRun.Status.REJECTED,
            started,
            error_code=exc.code,
            error_detail=exc.detail,
        )
        transition(doc, DocumentState.REJECTED, error_code=exc.code, error_detail=exc.detail)
        record_event(
            org=doc.org_id,
            action="document.rejected",
            target=doc,
            metadata={"code": exc.code, "stage": stage.name},
        )
        log.info("stage.rejected", code=exc.code)
        return "rejected"
    except Exception as exc:
        code = exc.code if isinstance(exc, TransientError) else ErrorCode.INTERNAL_ERROR
        detail = getattr(exc, "detail", "") or f"{type(exc).__name__}: {exc}"[:500]
        if task.request.retries < MAX_RETRIES:
            _finish(
                run, ProcessingRun.Status.RETRYING, started, error_code=code, error_detail=detail
            )
            log.warning("stage.retrying", code=code, attempt=attempt)
            if task.request.is_eager:  # tests/dev: re-run inline, skipping the countdown
                return str(task.apply(args=[document_id], retries=task.request.retries + 1).result)
            raise task.retry(countdown=backoff_seconds(task.request.retries), exc=exc) from exc
        _finish(run, ProcessingRun.Status.FAILED, started, error_code=code, error_detail=detail)
        doc.refresh_from_db(fields=["state"])
        if doc.state not in TERMINAL_STATES:
            transition(
                doc,
                DocumentState.FAILED,
                error_code=ErrorCode.MAX_RETRIES_EXCEEDED,
                error_detail=f"{stage.name}: {detail}"[:500],
            )
        log.error("stage.failed", code=code)
        return "failed"

    _finish(run, ProcessingRun.Status.SUCCEEDED, started)
    if stage.next_task:
        TASK_FOR_STAGE[stage.next_task].delay(document_id)
    return "ok"


def _stage_task(name: str):  # type: ignore[no-untyped-def]
    @shared_task(
        bind=True,
        name=f"ingestion.{name}",
        max_retries=MAX_RETRIES,
        acks_late=True,
        soft_time_limit=settings.EXTRACTION_TIMEOUT_SECONDS + 30,
        time_limit=settings.EXTRACTION_TIMEOUT_SECONDS + 60,
    )
    def task(self: Task, document_id: str) -> str:
        return run_stage(self, STAGES[name], document_id)

    return task


validate_task = _stage_task("validate")
extract_task = _stage_task("extract")
parse_task = _stage_task("parse")
index_task = _stage_task("index")

TASK_FOR_STAGE = {
    "validate": validate_task,
    "extract": extract_task,
    "parse": parse_task,
    "index": index_task,
}


@shared_task(name="ingestion.reap_stuck")
def reap_stuck_documents() -> int:
    """Re-enqueue documents stuck mid-pipeline (lost task, worker crash); fail repeat offenders."""
    cutoff = timezone.now() - timedelta(minutes=settings.STUCK_DOCUMENT_MINUTES)
    stuck = Document.objects.unscoped().filter(
        state__in=list(RESUME_STAGE), state_changed_at__lt=cutoff
    )
    count = 0
    for doc in stuck.iterator():
        if doc.attempts >= MAX_REAPS:
            transition(
                doc,
                DocumentState.FAILED,
                error_code=ErrorCode.MAX_RETRIES_EXCEEDED,
                error_detail="stuck in pipeline",
            )
            continue
        Document.objects.unscoped().filter(pk=doc.pk).update(
            attempts=doc.attempts + 1, state_changed_at=timezone.now()
        )
        TASK_FOR_STAGE[RESUME_STAGE[doc.state]].delay(str(doc.pk))
        count += 1
    if count:
        log.warning("reaper.requeued", count=count)
    return count
