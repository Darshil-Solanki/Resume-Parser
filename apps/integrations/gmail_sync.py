"""Gmail label sync: new messages under the chosen label -> attachments -> documents."""

import email
import email.policy
from typing import Any

import structlog
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.compliance.services import record_event
from apps.core import crypto
from apps.documents.models import DocumentSource, LegalBasis
from apps.integrations.gmail import GmailClient, GmailError
from apps.integrations.inbound import MAX_ATTACHMENTS, _attachments
from apps.integrations.models import EmailConnection, InboundMessage
from apps.parsing.filetypes import SUPPORTED_EXTENSIONS

log = structlog.get_logger(__name__)


def _client_for(conn: EmailConnection, client: GmailClient | None = None) -> GmailClient:
    client = client or GmailClient()
    client.refresh(crypto.decrypt_field(conn.refresh_token_ciphertext))
    return client


def _ingest_message(conn: EmailConnection, client: GmailClient, message_id: str) -> int:
    from apps.documents.services import ingest_file

    raw, labels = client.raw_message(message_id)
    if conn.label_id not in labels:  # never process mail outside the chosen label
        return 0
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    try:
        with transaction.atomic():
            record = InboundMessage.all_objects.create(
                org_id=conn.org_id,
                connection=conn,
                provider="gmail",
                provider_message_id=f"{conn.pk}:{message_id}",
                from_addr=str(msg.get("from", ""))[:254],
                subject=str(msg.get("subject", ""))[:300],
                received_at=timezone.now(),
                status=InboundMessage.Status.RECEIVED,
            )
    except IntegrityError:
        return 0  # already processed
    attachments = _attachments(msg)  # type: ignore[arg-type]
    accepted = 0
    for name, data in attachments[:MAX_ATTACHMENTS]:
        if name.lower().endswith(SUPPORTED_EXTENSIONS):
            accepted += ingest_file(
                org=conn.org,
                filename=name,
                data=data,
                legal_basis=LegalBasis.RECRUITER_FORWARDED,
                source=DocumentSource.GMAIL,
                uploaded_by=conn.user,
                source_message_id=record.pk,
            ).ok
    record.attachments_total, record.attachments_accepted = len(attachments), accepted
    record.status = InboundMessage.Status.ACCEPTED if accepted else InboundMessage.Status.REJECTED
    record.reject_reason = "" if accepted else "no_supported_attachments"
    record.save()
    return accepted


def sync_connection(conn: EmailConnection, client: GmailClient | None = None) -> int:
    if conn.status != EmailConnection.Status.ACTIVE or not conn.refresh_token_ciphertext:
        return 0
    try:
        client = _client_for(conn, client)
        if conn.history_id:
            try:
                ids, new_history = client.added_since(conn.history_id, conn.label_id)
            except GmailError as exc:
                if str(exc) != "not_found":
                    raise
                ids, new_history = client.message_ids(conn.label_id), ""  # history expired
        else:
            ids, new_history = client.message_ids(conn.label_id), ""
        new_history = new_history or str(client.profile().get("historyId", ""))
        accepted = sum(_ingest_message(conn, client, mid) for mid in ids)
        conn.history_id, conn.last_synced_at, conn.last_error = new_history, timezone.now(), ""
        conn.save(update_fields=["history_id", "last_synced_at", "last_error", "updated_at"])
        record_event(
            org=conn.org_id,
            action="integration.gmail_synced",
            target=conn,
            metadata={"messages": len(ids), "documents": accepted},
        )
        return accepted
    except GmailError as exc:
        conn.status, conn.last_error = EmailConnection.Status.ERROR, str(exc)[:300]
        conn.save(update_fields=["status", "last_error", "updated_at"])
        log.warning("gmail.sync_failed", connection_id=str(conn.pk), error=str(exc))
        return 0


def disconnect(conn: EmailConnection, *, actor: Any, client: GmailClient | None = None) -> None:
    token = conn.refresh_token_ciphertext
    if token:
        try:
            (client or GmailClient()).revoke(crypto.decrypt_field(token))
        except Exception as exc:  # revoke is best effort; local deletion always happens
            log.warning("gmail.revoke_failed", error=str(exc))
    conn.refresh_token_ciphertext, conn.status = "", EmailConnection.Status.REVOKED
    conn.save(update_fields=["refresh_token_ciphertext", "status", "updated_at"])
    record_event(org=conn.org_id, actor=actor, action="integration.gmail_disconnected", target=conn)
