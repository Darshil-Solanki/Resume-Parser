"""Keyword (full-text) search with one interface and two engines.

* PostgreSQL: a weighted ``tsvector`` column + GIN index, ``websearch_to_tsquery`` and
  ``ts_rank_cd`` (cover density).
* SQLite (default): an FTS5 virtual table with the porter stemmer, ranked with ``bm25`` using
  the same column weights.

Weights: skills A (10), titles/companies B (4), free text C (1). Candidate names are never
indexed, so they cannot influence relevance.
"""

import re
import uuid
from typing import Any

from django.db import connection
from django.db.models import F, QuerySet

FTS_TABLE = "candidates_candidate_fts"

# ---- DDL (used by candidates migration 0003) -------------------------------------------------

POSTGRES_FORWARD = [
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    "CREATE INDEX IF NOT EXISTS cand_search_gin ON candidates_candidate USING gin (search_vector)",
    "CREATE INDEX IF NOT EXISTS cand_email_hash_gin ON candidates_candidate"
    " USING gin (email_hashes)",
    "CREATE INDEX IF NOT EXISTS cand_phone_hash_gin ON candidates_candidate"
    " USING gin (phone_hashes)",
    "CREATE INDEX IF NOT EXISTS cand_name_trgm ON candidates_candidate"
    " USING gin (full_name gin_trgm_ops)",
]
POSTGRES_REVERSE = [
    f"DROP INDEX IF EXISTS {name}"
    for name in ("cand_search_gin", "cand_email_hash_gin", "cand_phone_hash_gin", "cand_name_trgm")
]
SQLITE_FORWARD = [
    f"CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5("
    " candidate_id UNINDEXED, org_id UNINDEXED, skills, titles, body,"
    " tokenize = 'porter unicode61')",
    # Deleting a candidate (erasure, retention purge) must also delete its index row.
    f"CREATE TRIGGER IF NOT EXISTS {FTS_TABLE}_cleanup AFTER DELETE ON candidates_candidate"  # noqa: S608  # nosec B608
    f" BEGIN DELETE FROM {FTS_TABLE} WHERE candidate_id = old.id; END",
]
SQLITE_REVERSE = [
    f"DROP TRIGGER IF EXISTS {FTS_TABLE}_cleanup",
    f"DROP TABLE IF EXISTS {FTS_TABLE}",
]


def install(schema_editor: Any, *, reverse: bool = False) -> None:
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        statements = POSTGRES_REVERSE if reverse else POSTGRES_FORWARD
    elif vendor == "sqlite":
        statements = SQLITE_REVERSE if reverse else SQLITE_FORWARD
    else:
        return
    for sql in statements:
        schema_editor.execute(sql, params=None)


# ---- indexing ---------------------------------------------------------------------------------


def _db_id(pk: Any) -> str:
    """How Django stores a UUID primary key on SQLite (32 hex chars)."""
    return uuid.UUID(str(pk)).hex


def index_document(candidate: Any, *, skills: str, titles: str, body: str) -> None:
    body = body[:100000]
    with connection.cursor() as cur:
        if connection.vendor == "postgresql":
            cur.execute(
                "UPDATE candidates_candidate SET search_vector ="
                " setweight(to_tsvector('english', %s), 'A') ||"
                " setweight(to_tsvector('english', %s), 'B') ||"
                " setweight(to_tsvector('english', %s), 'C') WHERE id = %s",
                [skills, titles, body, candidate.pk],
            )
        else:
            cid = _db_id(candidate.pk)
            cur.execute(f"DELETE FROM {FTS_TABLE} WHERE candidate_id = %s", [cid])  # noqa: S608  # nosec B608
            cur.execute(
                f"INSERT INTO {FTS_TABLE} (candidate_id, org_id, skills, titles, body)"  # noqa: S608  # nosec B608
                " VALUES (%s, %s, %s, %s, %s)",
                [cid, _db_id(candidate.org_id), skills, titles, body],
            )


# ---- querying ---------------------------------------------------------------------------------

_STOPWORDS_TEXT = (
    "a an and are as at be by for from has have in into is it of on or our that the their "
    "this to was were will with who"
)
_STOPWORDS = frozenset(_STOPWORDS_TEXT.split())
_TOKEN = re.compile(r'(-?)"([^"]+)"|(\S+)')


def to_fts5_query(q: str) -> str:
    """Translate web-search syntax (as accepted by Postgres ``websearch_to_tsquery``) into an
    FTS5 MATCH expression: words are ANDed, ``"quoted phrases"`` stay phrases, ``or`` is OR,
    ``-word`` excludes. Every term is quoted, so user input cannot inject FTS5 operators."""
    groups: list[list[str]] = [[]]
    negatives: list[str] = []
    for m in _TOKEN.finditer(q):
        neg, phrase, word = m.group(1), m.group(2), m.group(3)
        if word is not None:
            if word.lower() == "or":
                if groups[-1]:
                    groups.append([])
                continue
            neg = "-" if word.startswith("-") and len(word) > 1 else ""
            phrase = word.lstrip("-") if neg else word
            if not neg and phrase.lower() in _STOPWORDS:
                continue
        terms = re.findall(r"\w+", phrase or "")
        if not terms:
            continue
        quoted = '"' + " ".join(terms) + '"'
        (negatives if neg else groups[-1]).append(quoted)
    positives = [" AND ".join(g) for g in groups if g]
    if not positives:
        return ""
    expr = " OR ".join(f"({p})" for p in positives) if len(positives) > 1 else positives[0]
    for n in negatives:
        expr = f"({expr}) NOT {n}"
    return expr


def ranked_ids(qs: QuerySet[Any], q: str, limit: int, *, org_id: Any = None) -> list[str]:
    """Candidate ids from ``qs`` (already tenant-scoped and filtered) matching ``q``, best
    first. ``org_id`` narrows the SQLite FTS scan; results are always re-filtered via ``qs``."""
    if connection.vendor == "postgresql":
        from django.contrib.postgres.search import SearchQuery, SearchRank

        query = SearchQuery(q, search_type="websearch", config="english")
        ranked = (
            qs.filter(search_vector=query)
            .annotate(rank=SearchRank(F("search_vector"), query, cover_density=True))
            .order_by("-rank", "-last_activity_at")
        )
        return [str(pk) for pk in ranked.values_list("pk", flat=True)[:limit]]

    match = to_fts5_query(q)
    if not match:
        return []
    sql = (
        f"SELECT candidate_id, bm25({FTS_TABLE}, 0.0, 0.0, 10.0, 4.0, 1.0) AS score"  # noqa: S608  # nosec B608
        f" FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH %s"
    )
    params: list[Any] = [match]
    if org_id is not None:
        sql += " AND org_id = %s"
        params.append(_db_id(org_id))
    with connection.cursor() as cur:
        cur.execute(sql + " ORDER BY score", params)
        scores = {str(uuid.UUID(cid)): score for cid, score in cur.fetchall()}
    if not scores:
        return []
    allowed: dict[str, Any] = {}
    ids = list(scores)
    for i in range(0, len(ids), 900):  # stay below SQLite's bound-parameter limit
        for pk, last in qs.filter(pk__in=ids[i : i + 900]).values_list("pk", "last_activity_at"):
            allowed[str(pk)] = last
    ordered = sorted(allowed, key=lambda cid: (scores[cid], -allowed[cid].timestamp()))
    return ordered[:limit]
