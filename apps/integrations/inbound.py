"""Email forwarding ingestion. Only messages sent to an org's unguessable address,
from an allow-listed, DMARC/DKIM-authenticated sender, are processed; anything else is
quarantined with metadata only. Attachments go through the normal upload pipeline."""

import email
import email.policy
import hashlib
import hmac
import time
from dataclasses import dataclass
from datetime import timedelta
from email.message import EmailMessage
from typing import Any

import structlog
from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.compliance.services import record_event
from apps.core import crypto
from apps.core.cache import CACHE_ERRORS
from apps.documents.models import DocumentSource, LegalBasis
from apps.integrations.models import InboundMailbox, InboundMessage
from apps.parsing.filetypes import SUPPORTED_EXTENSIONS

log = structlog.get_logger(__name__)
MAX_ATTACHMENTS = 10
MAX_SKEW_SECONDS = 300
RAW_RETENTION_DAYS = 7


class WebhookAuthError(Exception):
    pass


def sign(body: bytes, timestamp: str, secret: str) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify_signature(body: bytes, timestamp: str, signature: str) -> None:
    secret = settings.INBOUND_WEBHOOK_SECRET
    if not secret:
        raise WebhookAuthError("webhook not configured")
    try:
        ts = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise WebhookAuthError("bad timestamp") from exc
    if abs(time.time() - ts) > MAX_SKEW_SECONDS:
        raise WebhookAuthError("stale timestamp")
    if not hmac.compare_digest(sign(body, timestamp, secret), signature or ""):
        raise WebhookAuthError("bad signature")


class NonceStoreUnavailable(RuntimeError):
    pass


def claim_nonce(message_id: str) -> bool:
    """Replay protection: True only the first time a message id is seen (within 24h).

    Raises NonceStoreUnavailable when the cache is down, so the webhook answers 503 and the
    sender retries later instead of the message being accepted without replay protection."""
    try:
        return bool(
            cache.add(
                f"inbound:nonce:{hashlib.sha256(message_id.encode()).hexdigest()}",
                1,
                timeout=86400,
            )
        )
    except CACHE_ERRORS as exc:
        raise NonceStoreUnavailable from exc


@dataclass
class Envelope:
    to: str
    from_addr: str
    message_id: str
    raw: bytes
    auth: dict[str, str]


def resolve_mailbox(to: str) -> InboundMailbox | None:
    local, _, domain = to.strip().lower().partition("@")
    if domain != settings.INBOUND_EMAIL_DOMAIN.lower():
        return None
    return InboundMailbox.all_objects.filter(address_token=local.split("+")[0]).first()


@transaction.atomic
def receive(env: Envelope) -> InboundMessage | None:
    """Store the (encrypted) raw message and enqueue processing. None = unknown address."""
    mailbox = resolve_mailbox(env.to)
    if mailbox is None:
        log.info("inbound.unknown_address")
        return None
    msg = email.message_from_bytes(env.raw, policy=email.policy.default)
    try:
        record = InboundMessage.all_objects.create(
            org_id=mailbox.org_id,
            mailbox=mailbox,
            provider_message_id=env.message_id[:300],
            from_addr=env.from_addr.lower()[:254],
            subject=str(msg.get("subject", ""))[:300],
            received_at=timezone.now(),
            auth_results=env.auth,
        )
    except IntegrityError:
        return None  # duplicate delivery
    sealed = crypto.encrypt_file(env.raw, aad=f"inbound:{record.pk}")
    key = storages["documents"].save(
        f"org/{mailbox.org_id}/inbound/{record.pk}", ContentFile(sealed.ciphertext)
    )
    InboundMessage.all_objects.filter(pk=record.pk).update(
        raw_storage_key=key,
        raw_wrapped_dek=sealed.wrapped_dek,
        raw_key_id=sealed.key_id,
        raw_expires_at=timezone.now() + timedelta(days=RAW_RETENTION_DAYS),
    )
    transaction.on_commit(lambda: _enqueue(record.pk))
    return record


def _enqueue(message_id: Any) -> None:
    from apps.integrations.tasks import process_inbound_task

    process_inbound_task.delay(str(message_id))


def _read_raw(m: InboundMessage) -> bytes:
    with storages["documents"].open(m.raw_storage_key, "rb") as fh:
        return crypto.decrypt_file(
            fh.read(), wrapped_dek=m.raw_wrapped_dek, key_id=m.raw_key_id, aad=f"inbound:{m.pk}"
        )


def sender_allowed(mailbox: InboundMailbox, sender: str) -> bool:
    sender = sender.lower()
    domain = sender.rpartition("@")[2]
    return sender in {s.lower() for s in mailbox.allowed_senders} or domain in {
        d.lower().lstrip("@") for d in mailbox.allowed_domains
    }


def authenticated(auth: dict[str, str]) -> bool:
    """DMARC pass, or SPF and DKIM both pass (verdicts from the signed provider payload)."""

    def ok(key: str) -> bool:
        return str(auth.get(key, "")).lower() == "pass"

    return ok("dmarc") or (ok("spf") and ok("dkim"))


def _attachments(msg: EmailMessage) -> list[tuple[str, bytes]]:
    out = []
    for part in msg.iter_attachments():
        name = part.get_filename() or ""
        if part.get_content_disposition() == "inline" and not name:
            continue
        payload = part.get_payload(decode=True)
        out.append((name, payload if isinstance(payload, bytes) else b""))
    return out


def _quarantine(
    m: InboundMessage, reason: str, status: str = InboundMessage.Status.QUARANTINED
) -> InboundMessage:
    m.status, m.reject_reason = status, reason
    m.save(update_fields=["status", "reject_reason", "attachments_total", "updated_at"])
    record_event(
        org=m.org_id,
        action=f"inbound.{status}",
        target=m,
        metadata={"reason": reason, "from_domain": m.from_addr.rpartition("@")[2]},
    )
    return m


def process(message_id: Any) -> InboundMessage:
    from apps.documents.services import ingest_file

    m = InboundMessage.objects.unscoped().select_related("mailbox", "org").get(pk=message_id)
    if m.status != InboundMessage.Status.RECEIVED:
        return m
    mb = m.mailbox
    if not mb.enabled:
        return _quarantine(m, "mailbox_disabled")
    if not sender_allowed(mb, m.from_addr):
        return _quarantine(m, "sender_not_allowed")
    if not authenticated(m.auth_results):
        return _quarantine(m, "sender_not_authenticated")
    today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if (
        InboundMessage.objects.for_org(m.org_id)
        .filter(mailbox=mb, status=InboundMessage.Status.ACCEPTED, received_at__gte=today)
        .count()
        >= mb.daily_limit
    ):
        return _quarantine(m, "daily_limit_exceeded")
    msg = email.message_from_bytes(_read_raw(m), policy=email.policy.default)
    attachments = _attachments(msg)  # type: ignore[arg-type]
    m.attachments_total = len(attachments)
    if not attachments:
        return _quarantine(m, "no_attachments", InboundMessage.Status.REJECTED)
    if len(attachments) > MAX_ATTACHMENTS:
        return _quarantine(m, "too_many_attachments")
    accepted = 0
    for name, data in attachments:
        if not name.lower().endswith(SUPPORTED_EXTENSIONS):
            continue  # inline images, signatures, calendar files...
        result = ingest_file(
            org=m.org,
            filename=name,
            data=data,
            legal_basis=LegalBasis.RECRUITER_FORWARDED,
            source=DocumentSource.EMAIL_FORWARD,
            source_message_id=m.pk,
        )
        accepted += result.ok
    m.attachments_accepted = accepted
    m.status = InboundMessage.Status.ACCEPTED if accepted else InboundMessage.Status.REJECTED
    m.reject_reason = "" if accepted else "no_supported_attachments"
    m.save(
        update_fields=[
            "status",
            "reject_reason",
            "attachments_total",
            "attachments_accepted",
            "updated_at",
        ]
    )
    record_event(
        org=m.org_id, action=f"inbound.{m.status}", target=m, metadata={"attachments": accepted}
    )
    return m


def purge_expired_raw() -> int:
    """Delete raw MIME after the retention window (attachments live on as Documents)."""
    n = 0
    for m in (
        InboundMessage.objects.unscoped()
        .filter(raw_expires_at__lt=timezone.now())
        .exclude(raw_storage_key="")
    ):
        storages["documents"].delete(m.raw_storage_key)
        InboundMessage.objects.unscoped().filter(pk=m.pk).update(
            raw_storage_key="", raw_wrapped_dek="", raw_expires_at=None
        )
        n += 1
    return n
