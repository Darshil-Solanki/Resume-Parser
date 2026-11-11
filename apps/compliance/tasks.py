from celery import shared_task


@shared_task(name="compliance.retention")
def retention_task() -> dict:
    from apps.compliance.privacy import run_retention

    return run_retention()
