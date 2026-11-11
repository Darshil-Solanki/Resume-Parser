from django.db.models import Count, Q, QuerySet

from apps.accounts.models import Organization
from apps.documents.models import TERMINAL_STATES, Document, DocumentState


def org_documents(
    org: Organization, *, state: str = "", source: str = "", tab: str = ""
) -> QuerySet[Document]:
    qs = Document.objects.for_org(org).select_related("uploaded_by").order_by("-created_at")
    if tab == "failed":
        qs = qs.filter(state__in=[DocumentState.FAILED, DocumentState.REJECTED])
    elif tab == "processing":
        qs = qs.exclude(state__in=TERMINAL_STATES)
    if state:
        qs = qs.filter(state=state)
    if source:
        qs = qs.filter(source=source)
    return qs


def get_document(org: Organization, document_id: object) -> Document | None:
    return Document.objects.for_org(org).filter(pk=document_id).first()


def state_counts(org: Organization) -> dict[str, int]:
    agg = Document.objects.for_org(org).aggregate(
        processing=Count("id", filter=~Q(state__in=TERMINAL_STATES)),
        failed=Count("id", filter=Q(state__in=[DocumentState.FAILED, DocumentState.REJECTED])),
        review=Count("id", filter=Q(state=DocumentState.NEEDS_REVIEW)),
        total=Count("id"),
    )
    return {k: int(v or 0) for k, v in agg.items()}
