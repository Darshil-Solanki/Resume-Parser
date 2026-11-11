from typing import Any

from django.db import transaction

from apps.accounts.models import Organization, User
from apps.compliance.services import record_event
from apps.integrations.models import InboundMailbox, new_token


class MailboxError(ValueError):
    pass


def _clean_list(values: Any) -> list[str]:
    if isinstance(values, str):
        values = values.replace("\n", ",").split(",")
    return sorted({v.strip().lower() for v in values if v and v.strip()})


def can_enable(org: Organization) -> str | None:
    """Mailboxes may only be enabled once the org states its lawful basis and notice."""
    if not org.setting("default_legal_basis"):
        return "Set a default lawful basis in organization settings first."
    if not org.setting("privacy_notice_url"):
        return "Add a privacy notice URL in organization settings first."
    return None


@transaction.atomic
def save_mailbox(
    org: Organization, *, user: User, data: dict[str, Any], mailbox: InboundMailbox | None = None
) -> InboundMailbox:
    mb = mailbox or InboundMailbox(org=org, created_by=user)
    mb.name = (data.get("name") or mb.name)[:100]
    mb.allowed_senders = _clean_list(data.get("allowed_senders", mb.allowed_senders))
    mb.allowed_domains = [
        d.lstrip("@") for d in _clean_list(data.get("allowed_domains", mb.allowed_domains))
    ]
    mb.daily_limit = int(data.get("daily_limit") or mb.daily_limit)
    enable = bool(data.get("enabled", mb.enabled))
    if enable and (reason := can_enable(org)):
        raise MailboxError(reason)
    if enable and not (mb.allowed_senders or mb.allowed_domains):
        raise MailboxError("Add at least one allowed sender or domain before enabling.")
    mb.enabled = enable
    mb.save()
    record_event(
        org=org,
        actor=user,
        action="integration.mailbox_saved",
        target=mb,
        metadata={
            "enabled": mb.enabled,
            "senders": len(mb.allowed_senders),
            "domains": mb.allowed_domains,
        },
    )
    return mb


@transaction.atomic
def rotate_token(mb: InboundMailbox, *, user: User) -> InboundMailbox:
    mb.address_token = new_token()
    mb.save(update_fields=["address_token", "updated_at"])
    record_event(org=mb.org_id, actor=user, action="integration.mailbox_rotated", target=mb)
    return mb
