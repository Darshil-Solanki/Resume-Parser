from celery import shared_task


@shared_task(
    name="ingestion.process_inbound",
    acks_late=True,
    max_retries=3,
    autoretry_for=(OSError,),
    retry_backoff=True,
)
def process_inbound_task(message_id: str) -> str:
    from apps.integrations.inbound import process

    return process(message_id).status


@shared_task(name="compliance.purge_inbound_raw")
def purge_inbound_raw() -> int:
    from apps.integrations.inbound import purge_expired_raw

    return purge_expired_raw()


@shared_task(name="ingestion.gmail_sync")
def gmail_sync_task() -> int:
    from apps.integrations.gmail_sync import sync_connection
    from apps.integrations.models import EmailConnection

    return sum(
        sync_connection(c)
        for c in EmailConnection.objects.unscoped()
        .filter(status=EmailConnection.Status.ACTIVE)
        .select_related("org", "user")
    )
