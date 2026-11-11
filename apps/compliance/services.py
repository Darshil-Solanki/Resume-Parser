import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.compliance.models import AuditEvent
from apps.core.net import client_ip

GENESIS_HASH = "0" * 64
SYSTEM_CHAIN = "system"


def _canonical(event: AuditEvent) -> bytes:
    payload = {
        "chain_key": event.chain_key,
        "seq": event.seq,
        "org_id": str(event.org_id) if event.org_id else None,
        "actor_type": event.actor_type,
        "actor_id": event.actor_id,
        "action": event.action,
        "target_type": event.target_type,
        "target_id": event.target_id,
        "ip": event.ip,
        "user_agent": event.user_agent,
        "request_id": event.request_id,
        "metadata": event.metadata,
        "created_at": event.created_at.isoformat(),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()


def compute_hash(event: AuditEvent) -> str:
    key = settings.AUDIT_HASH_KEY.encode()
    return hmac.new(key, event.prev_hash.encode() + _canonical(event), hashlib.sha256).hexdigest()


def _actor(actor: Any) -> tuple[str, str]:
    if actor is None:
        return AuditEvent.ActorType.SYSTEM, ""
    if getattr(actor, "is_authenticated", False):
        return AuditEvent.ActorType.USER, str(actor.pk)
    return AuditEvent.ActorType.ANONYMOUS, ""


def _request_meta(request: Any) -> dict[str, Any]:
    if request is None:
        return {"ip": None, "user_agent": "", "request_id": ""}
    return {
        "ip": client_ip(request),
        "user_agent": request.META.get("HTTP_USER_AGENT", "")[:300],
        "request_id": getattr(request, "request_id", ""),
    }


def record_event(
    *,
    action: str,
    org: Any = None,
    actor: Any = None,
    target: Any = None,
    target_type: str = "",
    target_id: str = "",
    metadata: dict[str, Any] | None = None,
    request: Any = None,
    actor_type: str | None = None,
) -> AuditEvent:
    """Append an event to the organization's chain. Safe to call inside other transactions."""
    org_id = getattr(org, "pk", org)
    chain_key = str(org_id) if org_id else SYSTEM_CHAIN
    resolved_actor_type, actor_id = _actor(actor)
    if target is not None:
        target_type = target_type or target._meta.label_lower
        target_id = target_id or str(target.pk)

    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                # Serialise appends per chain so seq/prev_hash never fork.
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"audit:{chain_key}"])
        # SQLite: transactions start IMMEDIATE (settings), so writers are already serialised.
        last = (
            AuditEvent.objects.filter(chain_key=chain_key)
            .order_by("-seq")
            .only("seq", "hash")
            .first()
        )
        event = AuditEvent(
            chain_key=chain_key,
            seq=(last.seq + 1) if last else 1,
            org_id=org_id,
            actor_type=actor_type or resolved_actor_type,
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            metadata=metadata or {},
            created_at=timezone.now(),
            prev_hash=last.hash if last else GENESIS_HASH,
            **_request_meta(request),
        )
        event.hash = compute_hash(event)
        event.save(force_insert=True)
    return event


@dataclass(frozen=True)
class ChainVerification:
    chain_key: str
    events_checked: int
    ok: bool
    first_bad_seq: int | None = None
    reason: str = ""


def verify_chain(chain_key: str) -> ChainVerification:
    expected_prev = GENESIS_HASH
    expected_seq = 1
    checked = 0
    for event in AuditEvent.objects.filter(chain_key=chain_key).order_by("seq").iterator():
        checked += 1
        if event.seq != expected_seq:
            return ChainVerification(chain_key, checked, False, event.seq, "sequence gap")
        if event.prev_hash != expected_prev:
            return ChainVerification(chain_key, checked, False, event.seq, "broken link")
        if not hmac.compare_digest(event.hash, compute_hash(event)):
            return ChainVerification(chain_key, checked, False, event.seq, "hash mismatch")
        expected_prev = event.hash
        expected_seq += 1
    return ChainVerification(chain_key, checked, True)


def verify_all_chains() -> list[ChainVerification]:
    keys = AuditEvent.objects.values_list("chain_key", flat=True).distinct().order_by("chain_key")
    return [verify_chain(k) for k in keys]
