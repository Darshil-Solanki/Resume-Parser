import uuid

from django.db import models


class AuditEvent(models.Model):
    """Append-only, hash-chained audit record.

    One chain per organization (``chain_key`` = org id, or ``system``). Each row's ``hash``
    is HMAC-SHA256(AUDIT_HASH_KEY, prev_hash || canonical payload). UPDATE/DELETE/TRUNCATE
    are blocked by a database trigger (see migration 0002). Rows hold identifiers, never
    resume content. There is no FK to org/user so purging tenant data never touches the log.
    """

    class ActorType(models.TextChoices):
        USER = "user"
        SYSTEM = "system"
        ANONYMOUS = "anonymous"

    id = models.BigAutoField(primary_key=True)
    chain_key = models.CharField(max_length=64)
    seq = models.PositiveBigIntegerField()
    org_id = models.UUIDField(null=True, blank=True, db_index=True)
    actor_type = models.CharField(max_length=20, choices=ActorType.choices)
    actor_id = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=80, db_index=True)
    target_type = models.CharField(max_length=80, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(db_index=True)
    prev_hash = models.CharField(max_length=64)
    hash = models.CharField(max_length=64, unique=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["chain_key", "seq"], name="uniq_audit_chain_seq")
        ]
        indexes = [models.Index(fields=["org_id", "created_at"])]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return (
            f"{self.created_at:%Y-%m-%d %H:%M:%S} {self.action} {self.target_type}:{self.target_id}"
        )


class SuppressionEntry(models.Model):
    """Blocks re-ingesting a candidate who was erased. Stores only an HMAC blind index."""

    org_id = models.UUIDField(db_index=True)
    value_hash = models.CharField(max_length=64)
    reason = models.CharField(max_length=60)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["org_id", "value_hash"], name="uniq_suppression")
        ]


class DataSubjectRequest(models.Model):
    """GDPR-style access / erasure / rectification request. Survives the erasure itself
    (it references the candidate by id only), so completion is provable."""

    class Kind(models.TextChoices):
        ACCESS = "access"
        ERASURE = "erasure"
        RECTIFICATION = "rectification"

    class Status(models.TextChoices):
        OPEN = "open"
        COMPLETED = "completed"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org_id = models.UUIDField(db_index=True)
    candidate_id = models.UUIDField(db_index=True)
    kind = models.CharField(max_length=15, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    requested_by_id = models.UUIDField(null=True, blank=True)
    reason = models.CharField(max_length=300, blank=True)
    due_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    verification = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
