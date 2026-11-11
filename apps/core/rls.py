"""Postgres Row-Level Security (defence in depth). Postgres only; a no-op on SQLite.

Each web request runs with ``app.org_id`` set to the active organization; FORCE'd policies
then hide other tenants' rows even from a query that forgot ``.for_org()``. Background jobs
run with the setting empty (system context) and rely on the application-level scoping.
"""

from collections.abc import Callable

from django.db import connection
from django.http import HttpRequest, HttpResponse

RLS_TABLES = [
    "candidates_candidate",
    "candidates_experience",
    "candidates_education",
    "candidates_candidateskill",
    "candidates_certification",
    "documents_document",
    "documents_extractedtext",
    "parsing_parseresult",
    "matching_matchresult",
]
POLICY = (
    "current_setting('app.org_id', true) IS NULL OR current_setting('app.org_id', true) = ''"
    " OR org_id::text = current_setting('app.org_id', true)"
)


def set_org(org_id: object | None) -> None:
    if connection.vendor != "postgresql":  # SQLite has no RLS (ADR-0007)
        return
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('app.org_id', %s, false)", [str(org_id or "")])


class RowLevelSecurityMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        org = getattr(request, "organization", None)
        set_org(org.pk if org is not None else None)
        try:
            return self.get_response(request)
        finally:
            set_org(None)  # connections are reused: never leak a tenant context
