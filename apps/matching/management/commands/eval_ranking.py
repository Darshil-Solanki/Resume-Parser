"""Ranking eval (ranking_v1): baseline vs AI ranker on a synthetic pool + counterfactual audit.

The AI half needs a configured LLM (GEMINI_API_KEY). Without one the report records the AI as
"unavailable" instead of fabricating numbers. Gate (ADR-0006): AI nDCG@10 >= baseline + 5%,
otherwise the default ranker should revert to baseline.
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.accounts.models import Organization, User
from apps.ai.clients import get_llm
from apps.candidates.models import Candidate, Education
from apps.jobs.models import JobDescription, JobRequirement
from apps.matching import services as match_services
from apps.matching.cards import build_card
from apps.matching.models import MatchRun
from apps.search.management.commands.eval_search import grade, ndcg
from apps.search.seeding import seed
from apps.search.vector import get_repository
from evals.generators.synthetic import TRACKS

JOBS = {
    "backend": ("Senior Backend Engineer", ["Python", "Django", "PostgreSQL"], ["Kubernetes"]),
    "frontend": ("Senior Frontend Engineer", ["React", "TypeScript"], ["Accessibility"]),
    "data": ("Data Scientist", ["Python", "PyTorch", "SQL"], ["Airflow"]),
    "devops": ("Platform Engineer", ["Kubernetes", "Terraform"], ["AWS", "Prometheus"]),
}


class Command(BaseCommand):
    help = "Evaluate baseline vs AI ranking and run the counterfactual bias audit."

    def add_arguments(self, parser):  # type: ignore[no-untyped-def]
        parser.add_argument("-n", type=int, default=120)
        parser.add_argument("--shortlist", type=int, default=20)

    def handle(self, *args, **o):  # type: ignore[no-untyped-def]
        org, _ = Organization.objects.get_or_create(
            slug="eval-ranking", defaults={"name": "Eval Ranking"}
        )
        user, _ = User.objects.get_or_create(email="eval-bot@example.com")
        Candidate.objects.for_org(org).delete()
        JobDescription.objects.for_org(org).delete()
        get_repository().delete_org(org.pk)
        rows = seed(org, o["n"], seed_value=33)
        truth = {str(c.pk): t for c, t in rows}
        ai_available = get_llm(org).enabled
        per_job = {}
        for track, (title, must, nice) in JOBS.items():
            desc = (
                f"{title}. {TRACKS[track][0][0]} work. Required: {', '.join(must)}. "
                f"Nice to have: {', '.join(nice)}."
            )
            job = JobDescription.all_objects.create(org=org, title=title, description=desc)
            for i, (value, imp) in enumerate(
                [(v, "must") for v in must] + [(v, "nice") for v in nice]
            ):
                from apps.taxonomy.services import canonicalize

                JobRequirement.all_objects.create(
                    org=org,
                    job=job,
                    kind="skill",
                    value=value,
                    skill_id=canonicalize(value),
                    importance=imp,
                    weight=2.0 if imp == "must" else 1.0,
                    confirmed=True,
                    ordinal=i,
                )
            run = match_services.start_run(
                job, user=user, shortlist_size=o["shortlist"], use_ai=ai_available
            )
            match_services.run_match(run.pk)
            run = MatchRun.objects.for_org(org).get(pk=run.pk)
            res = list(run.results.order_by("rank"))
            grades = {
                cid: grade(track, set(must + nice), t.track, set(t.skills))
                for cid, t in truth.items()
            }
            ideal = list(grades.values())
            baseline_order = sorted(res, key=lambda r: r.baseline_rank)
            entry = {
                "ranker": run.ranker,
                "baseline_ndcg@10": round(
                    ndcg([grades[str(r.candidate_id)] for r in baseline_order], ideal), 3
                ),
            }
            if run.ranker == MatchRun.Ranker.AI:
                entry["ai_ndcg@10"] = round(
                    ndcg([grades[str(r.candidate_id)] for r in res], ideal), 3
                )
                flagged = [f for r in res for f in r.flags]
                entry["unverified_evidence_rate"] = round(
                    flagged.count("unverified_evidence") / max(run.ai_scored, 1), 3
                )
            per_job[track] = entry

        # Counterfactual: identity swaps must not change what any model sees.
        identical = 0
        sample = [c for c, _ in rows[:20]]
        for c in sample:
            before = build_card(c, "C-001")
            original = (
                c.full_name,
                list(
                    Education.objects.for_org(org)
                    .filter(candidate=c)
                    .values_list("pk", "institution", "end_year")
                ),
            )
            c.full_name = "Counterfactual Person"
            c.save(update_fields=["full_name"])
            Education.objects.for_org(org).filter(candidate=c).update(
                institution="Other U", end_year=1999
            )
            identical += build_card(c, "C-001") == before
            c.full_name = original[0]
            c.save(update_fields=["full_name"])
            for pk, inst, year in original[1]:
                Education.objects.for_org(org).filter(pk=pk).update(institution=inst, end_year=year)
        base = [v["baseline_ndcg@10"] for v in per_job.values()]
        ai = [v["ai_ndcg@10"] for v in per_job.values() if "ai_ndcg@10" in v]
        summary = {
            "dataset": "ranking_v1",
            "n": o["n"],
            "ai_available": ai_available,
            "llm_model": get_llm(org).model,
            "per_job": per_job,
            "baseline_ndcg@10_mean": round(sum(base) / len(base), 3),
            "ai_ndcg@10_mean": round(sum(ai) / len(ai), 3) if ai else None,
            "ai_gate_passed": (sum(ai) / len(ai) >= 1.05 * sum(base) / len(base)) if ai else None,
            "counterfactual_card_identical_rate": round(identical / len(sample), 3),
        }
        out = Path(settings.BASE_DIR) / "evals" / "reports" / "ranking_v1.json"
        out.write_text(json.dumps(summary, indent=2))
        self.stdout.write(json.dumps(summary, indent=2))
