"""Match runs: retrieve -> baseline pre-score -> AI rank a quota-capped shortlist -> store.

The final order is the AI score (validated), ties broken by baseline. Candidates the AI has
not (yet) scored follow, in baseline order. If the AI is unavailable the whole run is labelled
"Baseline (AI unavailable)" and the AI pass can be resumed later.
"""

import math
from typing import Any

import structlog
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.ai.clients import LLMUnavailableError, get_llm, quota_remaining
from apps.candidates.models import Candidate, Experience
from apps.compliance.services import record_event
from apps.jobs.models import JobDescription, JobRequirement
from apps.matching import ai_ranker
from apps.matching.baseline import DEFAULT_WEIGHTS, RANKING_VERSION, score_candidate
from apps.matching.cards import build_card
from apps.matching.models import MatchFeedback, MatchResult, MatchRun
from apps.taxonomy.seed import TAXONOMY_VERSION

log = structlog.get_logger(__name__)
MUST_HAVE_MODES = ("penalize", "filter", "show_only")


class MatchError(ValueError):
    pass


def _req_snapshot(job: JobDescription) -> list[dict[str, Any]]:
    return [
        {
            "id": str(r.pk),
            "kind": r.kind,
            "value": r.value,
            "importance": r.importance,
            "min_years": r.min_years,
            "weight": r.weight,
            "skill_id": r.skill_id,
        }
        for r in JobRequirement.objects.for_org(job.org_id).filter(job=job, confirmed=True)
    ]


@transaction.atomic
def start_run(
    job: JobDescription,
    *,
    user: User,
    weights: dict[str, float] | None = None,
    must_have_mode: str = "penalize",
    shortlist_size: int | None = None,
    use_ai: bool = True,
    stability_check: bool = False,
) -> MatchRun:
    if job.status == JobDescription.Status.CLOSED:
        raise MatchError("This job is closed. Reopen it (Edit job) to run a new match.")
    reqs = _req_snapshot(job)
    if not reqs:
        raise MatchError("Confirm at least one requirement before running a match.")
    if must_have_mode not in MUST_HAVE_MODES:
        raise MatchError("Unknown must-have mode.")
    w = {**DEFAULT_WEIGHTS}
    for k, v in (weights or {}).items():
        if k in DEFAULT_WEIGHTS:
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(f):
                w[k] = min(max(f, 0.0), 1.0)
    if not any(w.values()):
        raise MatchError("At least one baseline weight must be above zero.")
    from apps.search.embeddings import get_embedder

    run = MatchRun.all_objects.create(
        org_id=job.org_id,
        job=job,
        triggered_by=user,
        params={
            "weights": w,
            "must_have_mode": must_have_mode,
            "use_ai": use_ai,
            "stability_check": stability_check,
            "shortlist_size": shortlist_size or settings.MATCH_AI_SHORTLIST,
        },
        requirements_snapshot=reqs,
        job_snapshot={
            "title": job.title,
            "description": job.description,
            "min_years": job.min_years,
        },
        ranking_version=RANKING_VERSION,
        rank_prompt_version=ai_ranker.PROMPT_VERSION,
        embed_model=get_embedder().name,
        taxonomy_version=TAXONOMY_VERSION,
        ranker=MatchRun.Ranker.AI if use_ai else MatchRun.Ranker.BASELINE,
    )
    record_event(
        org=job.org_id,
        actor=user,
        action="match.run_started",
        target=run,
        metadata={"job_id": str(job.pk), "must_have_mode": must_have_mode},
    )
    transaction.on_commit(lambda: _enqueue(run.pk))
    return run


def _enqueue(run_id: Any) -> None:
    from apps.matching.tasks import run_match_task

    run_match_task.delay(str(run_id))


def _retrieve(run: MatchRun) -> tuple[list[Candidate], dict[str, float]]:
    """Hybrid retrieval with the JD as query. Returns candidates + scaled semantic scores."""
    from apps.search.services import hybrid_search

    job = run.job_snapshot
    reqs = run.requirements_snapshot
    filters: dict[str, Any] = {}
    if run.params["must_have_mode"] == "filter":
        filters["skills_all"] = [
            r["skill_id"]
            for r in reqs
            if r["kind"] == "skill" and r["importance"] == "must" and r["skill_id"]
        ]
    q = " ".join(r["value"] for r in reqs if r["kind"] in {"skill", "keyword", "certification"})
    sem_text = f"{job['title']}\n{job['description'][:2000]}"
    result = hybrid_search(
        run.org,
        q=q,
        semantic_text=sem_text,
        filters=filters,
        mode="hybrid",
        page_size=settings.SEARCH_LEG_LIMIT,
    )
    if not result.hits:  # OR-semantics fallback: keyword AND of all terms can be too strict
        result = hybrid_search(
            run.org,
            q="",
            semantic_text=sem_text,
            filters=filters,
            mode="hybrid",
            page_size=settings.SEARCH_LEG_LIMIT,
        )
    raw = {}
    for h in result.hits:
        top = sorted((c["score"] for c in h.matched_chunks), reverse=True)[:3]
        raw[str(h.candidate.pk)] = sum(top) / len(top) if top else 0.0
    lo, hi = (min(raw.values()), max(raw.values())) if raw else (0.0, 0.0)
    scaled = {k: ((v - lo) / (hi - lo) if hi > lo else (1.0 if v else 0.0)) for k, v in raw.items()}
    return [h.candidate for h in result.hits], scaled


def _experience_vectors(cands: list[Candidate]) -> dict[str, list[float]]:
    from apps.search.embeddings import get_embedder

    exps = list(Experience.objects.unscoped().filter(candidate__in=cands))
    if not exps:
        return {}
    vecs = get_embedder().embed_documents([f"{e.title}\n{e.description[:1000]}" for e in exps])
    return {str(e.pk): v for e, v in zip(exps, vecs, strict=True)}


def _alias(i: int) -> str:
    return f"C-{i + 1:03d}"


def run_match(run_id: Any) -> MatchRun:
    run = MatchRun.objects.unscoped().select_related("job", "org").get(pk=run_id)
    if run.status not in {MatchRun.Status.QUEUED, MatchRun.Status.RUNNING}:
        return run
    MatchRun.objects.unscoped().filter(pk=run.pk).update(status=MatchRun.Status.RUNNING)
    try:
        _baseline_phase(run)
        if run.params.get("use_ai", True):
            ai_phase(run)
        _finalize_ranks(run)
        run.status = MatchRun.Status.DONE
    except Exception as exc:
        log.exception("match.run_failed", run_id=str(run.pk))
        run.status, run.error = MatchRun.Status.FAILED, str(exc)[:300]
    run.finished_at = timezone.now()
    run.save()
    return run


def _baseline_phase(run: MatchRun) -> None:
    from apps.search.embeddings import get_embedder

    reqs = list(
        JobRequirement.objects.for_org(run.org_id).filter(
            pk__in=[r["id"] for r in run.requirements_snapshot]
        )
    )
    cands, semantic = _retrieve(run)
    job = run.job_snapshot
    job_vec = get_embedder().embed_query(f"{job['title']}\n{job['description'][:2000]}")
    exp_vecs = _experience_vectors(cands)
    scored = []
    for c in cands:
        s = score_candidate(
            c,
            requirements=reqs,
            job_title=job["title"],
            job_min_years=job.get("min_years"),
            job_vector=job_vec,
            exp_vectors=exp_vecs,
            semantic=semantic.get(str(c.pk), 0.0),
            weights=run.params["weights"],
            must_have_mode=run.params["must_have_mode"],
        )
        scored.append((c, s))
    scored.sort(key=lambda t: -t[1].score)
    MatchResult.objects.for_org(run.org_id).filter(run=run).delete()
    MatchResult.all_objects.bulk_create(
        [
            MatchResult(
                org_id=run.org_id,
                run=run,
                candidate=c,
                alias=_alias(i),
                baseline_rank=i + 1,
                rank=i + 1,
                baseline_score=s.score,
                breakdown=s.components,
                baseline_explanation=s.explanation(),
            )
            for i, (c, s) in enumerate(scored)
        ]
    )
    run.candidate_count = len(scored)


def ai_phase(run: MatchRun) -> None:
    """Score pending/shortlisted results with the AI. Safe to call again to resume."""
    llm = get_llm(run.org)
    results = list(
        MatchResult.objects.for_org(run.org_id)
        .filter(run=run)
        .order_by("baseline_rank")
        .select_related("candidate")
    )
    if not llm.enabled:
        run.ranker = MatchRun.Ranker.BASELINE_FALLBACK
        return
    budget = max(quota_remaining(run.org_id) - settings.MATCH_QUOTA_RESERVE, 0)
    shortlist_size = min(
        int(run.params.get("shortlist_size", settings.MATCH_AI_SHORTLIST)), len(results)
    )
    shortlist = results[:shortlist_size]
    run.ai_shortlist_size = shortlist_size
    for r in results[shortlist_size:]:
        r.ai_status = MatchResult.AIStatus.SKIPPED
    scored_now = 0
    for r in shortlist:
        if r.ai_status == MatchResult.AIStatus.DONE:
            continue
        if scored_now >= budget:
            r.ai_status = MatchResult.AIStatus.PENDING
            continue
        r.card = r.card or build_card(r.candidate, r.alias)
        try:
            a = ai_ranker.assess(
                llm,
                job=run.job_snapshot,
                requirements=run.requirements_snapshot,
                card=r.card,
                org_id=run.org_id,
            )
        except LLMUnavailableError as exc:
            r.ai_status = (
                MatchResult.AIStatus.PENDING
                if exc.reason in {"rate_limited", "quota_exhausted"}
                else MatchResult.AIStatus.FAILED
            )
            if exc.reason in {"rate_limited", "quota_exhausted"}:
                budget = scored_now  # stop spending; resume later
            continue
        validated, score, flags = ai_ranker.validate(
            a, card=r.card, requirements=run.requirements_snapshot
        )
        if a.alias != r.alias:
            flags.append("alias_mismatch")
        r.ai_output_raw, r.ai_output_validated = a.model_dump(mode="json"), validated
        r.ai_score, r.ai_confidence = score, a.confidence
        r.ai_status = MatchResult.AIStatus.DONE
        r.flags = sorted(set(r.flags) | set(flags))
        scored_now += 1
    if run.params.get("stability_check"):
        _stability_check(run, llm, [r for r in shortlist if r.ai_status == "done"][:10])
    for r in results:
        r.save()
    done = sum(1 for r in results if r.ai_status == MatchResult.AIStatus.DONE)
    run.ai_scored = done
    run.llm_model = llm.model
    run.ranker = MatchRun.Ranker.AI if done else MatchRun.Ranker.BASELINE_FALLBACK


def _stability_check(run: MatchRun, llm: Any, results: list[MatchResult]) -> None:
    """Re-score with the requirement list reversed (different prompt -> no cache hit)."""
    reversed_reqs = list(reversed(run.requirements_snapshot))
    for r in results:
        try:
            a = ai_ranker.assess(
                llm,
                job=run.job_snapshot,
                requirements=reversed_reqs,
                card=r.card,
                org_id=run.org_id,
            )
        except LLMUnavailableError:
            return
        _, second, _ = ai_ranker.validate(a, card=r.card, requirements=run.requirements_snapshot)
        if r.ai_score is not None and abs(second - r.ai_score) > ai_ranker.UNSTABLE_SPREAD:
            r.flags = sorted(set(r.flags) | {"unstable"})


def _finalize_ranks(run: MatchRun) -> None:
    results = list(MatchResult.objects.for_org(run.org_id).filter(run=run))
    ai_done = sorted(
        [r for r in results if r.ai_score is not None],
        key=lambda r: (-r.ai_score, -r.baseline_score),
    )  # type: ignore[operator]
    rest = sorted([r for r in results if r.ai_score is None], key=lambda r: r.baseline_rank)
    for i, r in enumerate(ai_done + rest, start=1):
        r.rank = i
        if r.ai_score is not None:
            gap = abs(r.ai_score - r.baseline_score * 100)
            if (
                gap > ai_ranker.DISAGREEMENT_POINTS
                or abs(r.rank - r.baseline_rank) >= ai_ranker.DISAGREEMENT_RANKS
            ):
                r.flags = sorted(set(r.flags) | {"review_recommended"})
        r.save(update_fields=["rank", "flags", "updated_at"])
    if run.ranker == MatchRun.Ranker.AI and not ai_done:
        run.ranker = MatchRun.Ranker.BASELINE_FALLBACK


def resume_ai(run: MatchRun) -> MatchRun:
    if (
        not MatchResult.objects.for_org(run.org_id)
        .filter(run=run, ai_status__in=[MatchResult.AIStatus.PENDING])
        .exists()
    ):
        return run
    ai_phase(run)
    _finalize_ranks(run)
    run.save()
    return run


@transaction.atomic
def record_feedback(
    result: MatchResult, *, user: User, label: str, note: str = ""
) -> MatchFeedback:
    if label not in MatchFeedback.Label.values:
        raise MatchError("Unknown feedback label.")
    fb = MatchFeedback.all_objects.create(
        org_id=result.org_id, result=result, user=user, label=label, note=note[:500]
    )
    record_event(
        org=result.org_id,
        actor=user,
        action="match.feedback",
        target=result,
        metadata={"label": label},
    )
    return fb
