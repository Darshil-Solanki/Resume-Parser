"""Search relevance eval (ranking_v1): keyword vs semantic vs hybrid on a synthetic pool.

Graded relevance per (query, candidate): 3 = same track and >= 2 query skills, 2 = same track,
1 = shares a query skill, 0 = otherwise. Paraphrase queries deliberately avoid exact skill
names to measure what semantic retrieval adds.
"""

import json
import math
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection

from apps.accounts.models import Organization
from apps.candidates.models import Candidate
from apps.search.seeding import seed
from apps.search.services import hybrid_search
from apps.search.vector import get_repository

QUERIES = [
    ("backend", "Python Django PostgreSQL backend engineer", {"Python", "Django", "PostgreSQL"}),
    ("backend", "builds scalable server-side APIs and distributed services", {"Microservices"}),
    ("frontend", "React TypeScript frontend developer", {"React", "TypeScript"}),
    ("frontend", "crafts accessible responsive user interfaces", {"Accessibility", "CSS"}),
    ("data", "data scientist PyTorch pandas SQL", {"PyTorch", "pandas", "SQL"}),
    ("data", "turns data into predictive models and business insight", {"Statistics"}),
    ("devops", "Kubernetes Terraform AWS platform engineer", {"Kubernetes", "Terraform", "AWS"}),
    ("devops", "automates infrastructure deployments and site reliability", {"Terraform"}),
]


def grade(track: str, skills: set[str], t_track: str, t_skills: set[str]) -> int:
    overlap = len({s.lower() for s in skills} & {s.lower() for s in t_skills})
    if t_track == track and overlap >= 2:
        return 3
    if t_track == track:
        return 2
    return 1 if overlap else 0


def ndcg(rels: list[int], ideal: list[int], k: int = 10) -> float:
    def dcg(xs: list[int]) -> float:
        return sum((2**r - 1) / math.log2(i + 2) for i, r in enumerate(xs[:k]))

    best = dcg(sorted(ideal, reverse=True))
    return dcg(rels) / best if best else 0.0


class Command(BaseCommand):
    help = "Evaluate keyword / semantic / hybrid search on a synthetic candidate pool."

    def add_arguments(self, parser):  # type: ignore[no-untyped-def]
        parser.add_argument("-n", type=int, default=200)

    def handle(self, *args, **o):  # type: ignore[no-untyped-def]
        org, _ = Organization.objects.get_or_create(
            slug="eval-search", defaults={"name": "Eval Search"}
        )
        Candidate.objects.for_org(org).delete()
        get_repository().delete_org(org.pk)
        rows = seed(org, o["n"], seed_value=21)
        truth = {str(c.pk): t for c, t in rows}
        results: dict[str, dict[str, float]] = {}
        for mode in ("keyword", "semantic", "hybrid", "hybrid_rerank"):
            nd, rec, mrr = [], [], []
            for track, q, skills in QUERIES:
                grades = {
                    cid: grade(track, skills, t.track, set(t.skills)) for cid, t in truth.items()
                }
                res = hybrid_search(
                    org,
                    q=q,
                    mode=mode.replace("_rerank", ""),
                    page_size=50,
                    rerank=mode.endswith("_rerank"),
                )
                ranked = [str(h.candidate.pk) for h in res.hits]
                rels = [grades[cid] for cid in ranked]
                nd.append(ndcg(rels, list(grades.values())))
                relevant = {cid for cid, g in grades.items() if g >= 2}
                rec.append(len(relevant & set(ranked)) / max(len(relevant), 1))
                first = next((i for i, cid in enumerate(ranked) if grades[cid] >= 2), None)
                mrr.append(1 / (first + 1) if first is not None else 0.0)
            results[mode] = {
                "ndcg@10": round(sum(nd) / len(nd), 3),
                "recall@50": round(sum(rec) / len(rec), 3),
                "mrr": round(sum(mrr) / len(mrr), 3),
            }
        kw, hy = results["keyword"]["ndcg@10"], results["hybrid"]["ndcg@10"]
        summary = {
            "dataset": "ranking_v1",
            "n": o["n"],
            "queries": len(QUERIES),
            "embedder": settings.EMBEDDER,
            "database": connection.vendor,
            "vector_backend": settings.VECTOR_BACKEND,
            "results": results,
            "hybrid_vs_keyword_ndcg_lift": round((hy - kw) / kw, 3) if kw else None,
        }
        out = Path(settings.BASE_DIR) / "evals" / "reports" / "search_ranking_v1.json"
        out.write_text(json.dumps(summary, indent=2))
        self.stdout.write(json.dumps(summary, indent=2))
