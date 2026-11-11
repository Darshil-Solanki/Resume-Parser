"""Document state machine. Transitions are conditional UPDATEs, so duplicate or concurrent
task deliveries become no-ops instead of double-processing."""

from django.utils import timezone

from apps.documents.models import Document, DocumentState

S = DocumentState

ALLOWED: dict[str, set[str]] = {
    S.RECEIVED: {S.VALIDATED, S.REJECTED, S.FAILED},
    S.VALIDATED: {S.TEXT_EXTRACTED, S.REJECTED, S.FAILED},
    S.TEXT_EXTRACTED: {S.PARSED, S.REJECTED, S.FAILED},
    S.PARSED: {S.INDEXED, S.REJECTED, S.FAILED},  # rejected: suppressed candidate
    S.INDEXED: {S.READY, S.NEEDS_REVIEW, S.FAILED},
    S.READY: {S.RECEIVED},  # reprocess
    S.NEEDS_REVIEW: {S.RECEIVED, S.READY},
    S.FAILED: {S.RECEIVED},  # admin retry
    S.REJECTED: set(),
}


class IllegalTransitionError(ValueError):
    pass


def transition(doc: Document, to: str, **fields: object) -> bool:
    """Move ``doc`` from its current in-memory state to ``to``. Returns False if another
    worker already moved it (the caller should then stop)."""
    if to not in ALLOWED.get(doc.state, set()):
        raise IllegalTransitionError(f"{doc.state} -> {to}")
    now = timezone.now()
    updated = (
        Document.objects.for_org(doc.org_id)
        .filter(pk=doc.pk, state=doc.state)
        .update(state=to, state_changed_at=now, **fields)
    )
    if updated:
        doc.state = to
        doc.state_changed_at = now
        for k, v in fields.items():
            setattr(doc, k, v)
    return bool(updated)
