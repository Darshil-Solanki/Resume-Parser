"""Hybrid candidate search: full-text (Postgres FTS or SQLite FTS5) + structured filters,
Qdrant dense vectors, RRF.

The relational database is authoritative: vector hits are re-hydrated and re-filtered there,
so a stale or foreign point can never surface.
"""

from dataclasses import dataclass, field
from typing import Any

import structlog
from django.conf import settings
from django.db import transaction

from apps.accounts.models import Organization
from apps.candidates.models import Candidate, CandidateSkill, Experience
from apps.candidates.selectors import org_candidates
from apps.core.models import OutboxEvent
from apps.search import keyword

log = structlog.get_logger(__name__)


def refresh_search_vector(c: Candidate) -> None:
    skills = " ".join(
        CandidateSkill.objects.for_org(c.org_id).filter(candidate=c).values_list("name", flat=True)
    )
    exps = list(
        Experience.objects.for_org(c.org_id)
        .filter(candidate=c)
        .values_list("title", "company", "description")
    )
    titles = " ".join([c.current_title, *(f"{t} {co}" for t, co, _ in exps)])
    body = " ".join([c.headline, c.summary, *(d for _, _, d in exps)])
    # Weights: skills A, titles/companies B, free text C. Names are deliberately NOT indexed:
    # they must not influence relevance.
    keyword.index_document(c, skills=skills, titles=titles, body=body)


def _kick_relay() -> None:
    from apps.search.tasks import relay_outbox

    try:
        relay_outbox.delay()
    except Exception as exc:  # broker down: the beat schedule will deliver it
        log.warning("outbox.kick_failed", error=str(exc))


def enqueue_index(c: Candidate) -> None:
    refresh_search_vector(c)
    OutboxEvent.objects.create(
        org_id=c.org_id, aggregate_type="candidate", aggregate_id=c.pk, event_type="upsert"
    )
    transaction.on_commit(_kick_relay)


def enqueue_delete(c: Candidate) -> None:
    OutboxEvent.objects.create(
        org_id=c.org_id, aggregate_type="candidate", aggregate_id=c.pk, event_type="delete"
    )
    transaction.on_commit(_kick_relay)


# --- search ---------------------------------------------------------------------------------------


@dataclass
class SearchHit:
    candidate: Candidate
    fused_score: float
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    semantic_score: float | None = None
    matched_chunks: list[dict[str, Any]] = field(default_factory=list)

    @property
    def legs(self) -> list[str]:
        return [
            n
            for n, r in (("keyword", self.keyword_rank), ("semantic", self.semantic_rank))
            if r is not None
        ]


@dataclass
class SearchResult:
    hits: list[SearchHit]
    total: int
    mode: str
    degraded: bool = False
    degraded_reason: str = ""


def rrf(rankings: list[list[str]], k: int = 60) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


def keyword_leg(org: Organization, q: str, filters: dict[str, Any], limit: int) -> list[str]:
    qs = org_candidates(org, filters=filters)
    if q.strip():
        return keyword.ranked_ids(qs, q, limit, org_id=org.pk)
    return [str(pk) for pk in qs.order_by("-last_activity_at").values_list("pk", flat=True)[:limit]]


def semantic_leg(
    org: Organization, text: str, filters: dict[str, Any], limit: int
) -> list[tuple[str, float, list[dict[str, Any]]]]:
    from apps.search.embeddings import embed_query_cached
    from apps.search.vector import get_repository

    return get_repository().search(
        org_id=org.pk, vector=embed_query_cached(text), filters=filters, limit=limit
    )


def hybrid_search(
    org: Organization,
    *,
    q: str = "",
    semantic_text: str | None = None,
    filters: dict[str, Any] | None = None,
    mode: str = "hybrid",
    page: int = 1,
    page_size: int = 20,
    rerank: bool = False,
) -> SearchResult:
    from apps.search.vector import VectorStoreUnavailableError

    filters = filters or {}
    limit = settings.SEARCH_LEG_LIMIT
    semantic_text = (semantic_text if semantic_text is not None else q).strip()
    keyword_ids: list[str] = []
    semantic: list[tuple[str, float, list[dict[str, Any]]]] = []
    degraded, reason = False, ""

    if mode in {"hybrid", "keyword"}:
        keyword_ids = keyword_leg(org, q, filters, limit)
    if mode in {"hybrid", "semantic"} and semantic_text:
        try:
            semantic = semantic_leg(org, semantic_text, filters, limit)
        except VectorStoreUnavailableError as exc:
            degraded, reason = True, "Semantic search is unavailable; showing keyword results."
            log.warning("search.semantic_unavailable", error=str(exc))
            if mode == "semantic":
                keyword_ids = keyword_leg(org, q, filters, limit)
    if not q.strip() and not semantic:
        keyword_ids = keyword_leg(org, "", filters, limit)

    semantic_ids = [cid for cid, _, _ in semantic]
    # Hydrate from the database, re-applying filters + tenant scope (drops stale/foreign hits).
    allowed = set(
        str(pk)
        for pk in org_candidates(org, filters=filters)
        .filter(pk__in=set(keyword_ids) | set(semantic_ids))
        .values_list("pk", flat=True)
    )
    keyword_ids = [i for i in keyword_ids if i in allowed]
    semantic_ids = [i for i in semantic_ids if i in allowed]
    fused = rrf([r for r in (keyword_ids, semantic_ids) if r], k=settings.RRF_K)
    ordered = sorted(fused, key=lambda i: -fused[i])
    rerank_text = semantic_text or q
    if rerank and rerank_text and ordered:
        from apps.search.rerank import rerank as cross_rerank

        top_k = settings.SEARCH_RERANK_TOP_K
        top = list(Candidate.objects.for_org(org).filter(pk__in=ordered[:top_k]))
        by_id = {str(c.pk): c for c in top}
        reranked = [
            str(c.pk)
            for c, _ in cross_rerank(rerank_text, [by_id[i] for i in ordered[:top_k] if i in by_id])
        ]
        ordered = reranked + ordered[top_k:]
    start = (page - 1) * page_size
    page_ids = ordered[start : start + page_size]
    cands = {str(c.pk): c for c in Candidate.objects.for_org(org).filter(pk__in=page_ids)}
    kw_rank = {cid: i + 1 for i, cid in enumerate(keyword_ids)}
    sem_rank = {cid: i + 1 for i, cid in enumerate(semantic_ids)}
    sem_info = {cid: (score, hits) for cid, score, hits in semantic}
    hits = [
        SearchHit(
            candidate=cands[cid],
            fused_score=round(fused[cid], 5),
            keyword_rank=kw_rank.get(cid),
            semantic_rank=sem_rank.get(cid),
            semantic_score=sem_info.get(cid, (None, []))[0],
            matched_chunks=sem_info.get(cid, (None, []))[1],
        )
        for cid in page_ids
        if cid in cands
    ]
    effective = "keyword" if degraded else mode
    return SearchResult(
        hits=hits, total=len(ordered), mode=effective, degraded=degraded, degraded_reason=reason
    )
