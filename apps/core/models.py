"""Base models and tenant isolation primitives.

Every tenant-owned model inherits ``TenantModel``. Its ``objects`` manager refuses to
evaluate a query that was not scoped with ``.for_org(org)`` (or explicitly opted out with
``.unscoped()``), so forgetting the tenant filter fails loudly instead of leaking data.
``all_objects`` is the plain default manager used by the admin, migrations and related
managers (access through an already-scoped parent object).
"""

import uuid
from typing import Any, Self

from django.db import models


class UnscopedTenantQueryError(RuntimeError):
    """Raised when a tenant model is queried without an organization scope."""


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class UUIDModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class TenantQuerySet(models.QuerySet):
    _org_scoped: bool = False

    def for_org(self, org: Any) -> Self:
        if org is None:
            raise UnscopedTenantQueryError("for_org() requires an organization")
        qs = self.filter(org=org)
        qs._org_scoped = True
        return qs

    def unscoped(self) -> Self:
        """Explicit opt-out for system jobs (retention, migrations, admin tooling)."""
        qs = self._chain()  # type: ignore[attr-defined]
        qs._org_scoped = True
        return qs

    def _clone(self) -> Self:
        clone = super()._clone()  # type: ignore[misc]
        clone._org_scoped = self._org_scoped
        return clone

    def _check_scope(self) -> None:
        if not self._org_scoped:
            raise UnscopedTenantQueryError(
                f"{self.model.__name__} queried without .for_org(org); "
                "use .unscoped() only for system-level jobs."
            )

    def _fetch_all(self) -> None:
        if self._result_cache is None:
            self._check_scope()
        super()._fetch_all()

    def count(self) -> int:
        self._check_scope()
        return super().count()

    def exists(self) -> bool:
        self._check_scope()
        return super().exists()

    def aggregate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self._check_scope()
        return super().aggregate(*args, **kwargs)

    def update(self, **kwargs: Any) -> int:
        self._check_scope()
        return super().update(**kwargs)

    def delete(self) -> tuple[int, dict[str, int]]:
        self._check_scope()
        return super().delete()

    def iterator(self, chunk_size: int | None = None):  # type: ignore[no-untyped-def]
        self._check_scope()
        return super().iterator(chunk_size=chunk_size)


class TenantManager(models.Manager.from_queryset(TenantQuerySet)):  # type: ignore[misc]
    pass


class TenantModel(UUIDModel, TimeStampedModel):
    org = models.ForeignKey(
        "accounts.Organization", on_delete=models.CASCADE, related_name="+", db_index=True
    )

    all_objects = models.Manager()
    objects = TenantManager()

    class Meta:
        abstract = True
        default_manager_name = "all_objects"


class OutboxEvent(models.Model):
    """Transactional outbox (ADR-0002): written in the same transaction as the domain change;
    a relay delivers it to Qdrant (or any other projection) with retries."""

    id = models.BigAutoField(primary_key=True)
    org_id = models.UUIDField(db_index=True)
    aggregate_type = models.CharField(max_length=40)
    aggregate_id = models.UUIDField()
    event_type = models.CharField(max_length=40)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=500, blank=True)
    available_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["processed_at", "available_at"])]
