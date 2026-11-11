from datetime import datetime

from django.db.models import Q, QuerySet

from apps.accounts.models import Organization
from apps.compliance.models import AuditEvent


def org_audit_events(
    org: Organization,
    *,
    action: str = "",
    prefixes: tuple[str, ...] = (),
    actor_id: str = "",
    since: datetime | None = None,
    until: datetime | None = None,
) -> QuerySet[AuditEvent]:
    qs = AuditEvent.objects.filter(org_id=org.pk)
    if action:
        qs = qs.filter(action__startswith=action)
    if prefixes:
        q = Q()
        for p in prefixes:
            q |= Q(action__startswith=p)
        qs = qs.filter(q)
    if actor_id:
        qs = qs.filter(actor_id=actor_id)
    if since:
        qs = qs.filter(created_at__gte=since)
    if until:
        qs = qs.filter(created_at__lt=until)
    return qs.order_by("-seq")
