import secrets

from django.conf import settings
from django.db import models

from apps.core.fields import ListField
from apps.core.models import TenantModel


def new_token() -> str:
    # 128+ bits, lowercase alphanumerics only (safe as an email local part)
    return secrets.token_hex(16)


class InboundMailbox(TenantModel):
    name = models.CharField(max_length=100, default="Resumes")
    address_token = models.CharField(max_length=64, unique=True, default=new_token)
    allowed_senders = ListField()
    allowed_domains = ListField()
    enabled = models.BooleanField(default=False)
    daily_limit = models.PositiveIntegerField(default=200)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    def __str__(self) -> str:
        return self.address

    @property
    def address(self) -> str:
        return f"{self.address_token}@{settings.INBOUND_EMAIL_DOMAIN}"


class InboundMessage(TenantModel):
    class Status(models.TextChoices):
        RECEIVED = "received"
        ACCEPTED = "accepted"
        REJECTED = "rejected"
        QUARANTINED = "quarantined"

    mailbox = models.ForeignKey(
        InboundMailbox, null=True, blank=True, on_delete=models.CASCADE, related_name="messages"
    )
    connection = models.ForeignKey(
        "integrations.EmailConnection",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="messages",
    )
    provider = models.CharField(max_length=20, default="cloudflare")
    provider_message_id = models.CharField(max_length=300)
    from_addr = models.CharField(max_length=254)
    subject = models.CharField(max_length=300, blank=True)
    received_at = models.DateTimeField()
    auth_results = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.RECEIVED)
    reject_reason = models.CharField(max_length=60, blank=True)
    attachments_total = models.PositiveSmallIntegerField(default=0)
    attachments_accepted = models.PositiveSmallIntegerField(default=0)
    raw_storage_key = models.CharField(max_length=300, blank=True)
    raw_wrapped_dek = models.TextField(blank=True)
    raw_key_id = models.CharField(max_length=32, blank=True)
    raw_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta(TenantModel.Meta):
        ordering = ["-received_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_message_id"], name="uniq_inbound_provider_message"
            )
        ]


class EmailConnection(TenantModel):
    """A user's own Gmail account, connected with read-only scope, limited to one label."""

    class Status(models.TextChoices):
        PENDING_LABEL = "pending_label", "Choose a label"
        ACTIVE = "active"
        ERROR = "error"
        REVOKED = "revoked"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="email_connections"
    )
    provider = models.CharField(max_length=20, default="gmail")
    account_email = models.CharField(max_length=254)
    refresh_token_ciphertext = models.TextField(blank=True)  # emptied on disconnect
    scopes = ListField()
    label_id = models.CharField(max_length=100, blank=True)
    label_name = models.CharField(max_length=200, blank=True)
    history_id = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_LABEL)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)

    class Meta(TenantModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["org", "user", "account_email"], name="uniq_email_connection"
            )
        ]
