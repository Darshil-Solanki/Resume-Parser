import os

from celery import Celery
from celery.signals import before_task_publish, task_prerun

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")

app = Celery("resume_intelligence")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

# Queues follow the pipeline stages (docs/pipeline.md). Routes are added as stages land.
QUEUES = ("default", "ingest", "extract", "parse_llm", "embed", "index", "maintenance")


@before_task_publish.connect
def _attach_correlation_id(headers=None, **_kwargs):
    """Propagate the request's correlation id into task headers."""
    import structlog

    ctx = structlog.contextvars.get_contextvars()
    if headers is not None and "request_id" in ctx:
        headers.setdefault("correlation_id", ctx["request_id"])


@task_prerun.connect
def _bind_correlation_id(task=None, **_kwargs):
    import structlog

    structlog.contextvars.clear_contextvars()
    correlation_id = getattr(task.request, "correlation_id", None) if task else None
    structlog.contextvars.bind_contextvars(
        task=task.name if task else None, correlation_id=correlation_id
    )
