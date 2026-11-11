"""Optional cross-encoder reranking of the top hybrid results.

A cross-encoder reads (query, candidate summary) jointly, which is more accurate than
comparing independent embeddings, but too slow for the whole pool, so it only reorders the
top ``SEARCH_RERANK_TOP_K`` fused results. The summary contains no name or contact details.
"""

import re
from functools import lru_cache
from typing import Protocol

from django.conf import settings

from apps.candidates.models import Candidate, CandidateSkill, Experience


class Reranker(Protocol):
    name: str

    def score(self, query: str, docs: list[str]) -> list[float]: ...


class CrossEncoderReranker:
    def __init__(self, model: str, cache_dir: str) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self.name = model
        self._model = TextCrossEncoder(model, cache_dir=cache_dir)

    def score(self, query: str, docs: list[str]) -> list[float]:
        return [float(s) for s in self._model.rerank(query, docs, batch_size=16)]


class OverlapReranker:
    """Deterministic test double: token-overlap score."""

    name = "overlap"

    def score(self, query: str, docs: list[str]) -> list[float]:
        q = set(re.findall(r"\w+", query.lower()))
        return [len(q & set(re.findall(r"\w+", d.lower()))) / (len(q) or 1) for d in docs]


@lru_cache(maxsize=1)
def get_reranker() -> Reranker:
    if settings.EMBEDDER == "hash":
        return OverlapReranker()
    return CrossEncoderReranker(settings.RERANK_MODEL, settings.FASTEMBED_CACHE_PATH)


def summary_text(c: Candidate) -> str:
    titles = (
        Experience.objects.for_org(c.org_id).filter(candidate=c).values_list("title", "description")
    )
    skills = (
        CandidateSkill.objects.for_org(c.org_id).filter(candidate=c).values_list("name", flat=True)
    )
    parts = [c.headline, c.current_title, "Skills: " + ", ".join(skills)]
    parts += [f"{t}: {d[:300]}" for t, d in titles]
    return "\n".join(p for p in parts if p)[:2000]


def rerank(query: str, candidates: list[Candidate]) -> list[tuple[Candidate, float]]:
    scores = get_reranker().score(query, [summary_text(c) for c in candidates])
    return sorted(zip(candidates, scores, strict=True), key=lambda t: -t[1])
