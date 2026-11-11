"""Deterministic baseline scorer (ADR-0006): pre-scores for the AI shortlist, is the fallback
ranking, and the cross-check for AI disagreement. Versioned; every input is recorded."""

import math
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz

from apps.candidates.models import Candidate, CandidateSkill, Certification, Education, Experience
from apps.jobs.models import JobRequirement
from apps.parsing.normalize import DEGREE_LEVELS, normalize_title
from apps.taxonomy.services import related_weight

RANKING_VERSION = "baseline-1.0"
DEFAULT_WEIGHTS = {"requirements": 0.45, "experience": 0.25, "semantic": 0.20, "title": 0.10}
LEVEL_ORDER = [lvl for lvl, _ in reversed(DEGREE_LEVELS)]  # high_school .. doctorate
RELEVANT_TITLE_RATIO = 70
RELEVANT_COSINE = 0.80
MISSING_MUST_PENALTY = 0.5


@dataclass
class ReqOutcome:
    requirement_id: str
    kind: str
    value: str
    importance: str
    status: str  # matched | related | missing
    credit: float
    evidence: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class BaselineScore:
    score: float
    components: dict[str, float]
    requirements: list[ReqOutcome]
    missing_must: list[str]
    relevant_experience: list[dict[str, Any]]

    def explanation(self) -> dict[str, Any]:
        return {
            "requirements": [r.__dict__ for r in self.requirements],
            "missing_must": self.missing_must,
            "relevant_experience": self.relevant_experience,
            "components": self.components,
        }


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _evaluate_requirement(
    req: JobRequirement,
    c: Candidate,
    skills: list[CandidateSkill],
    edu: list[Education],
    certs: list[Certification],
    exps: list[Experience],
) -> ReqOutcome:
    out = ReqOutcome(str(req.pk), req.kind, req.value, req.importance, "missing", 0.0)
    if req.kind == JobRequirement.Kind.SKILL:
        have = {s.skill_id: s for s in skills if s.skill_id}
        by_name = {s.name.lower(): s for s in skills}
        hit = have.get(req.skill_id) if req.skill_id else by_name.get(req.value.lower())
        if hit is not None:
            years_ok = not req.min_years or (hit.months or 0) >= req.min_years * 12
            out.status, out.credit = ("matched", 1.0) if years_ok else ("related", 0.6)
            out.evidence = [
                {
                    "skill": hit.name,
                    "months": hit.months,
                    "evidence": hit.evidence[:1],
                    "document_id": str(hit.document_id) if hit.document_id else None,
                }
            ]
        elif req.skill_id:
            best = max(
                ((related_weight(sid, req.skill_id), s) for sid, s in have.items()),
                default=(0.0, None),
                key=lambda t: t[0],
            )
            if best[0] >= 0.5 and best[1] is not None:
                out.status, out.credit = "related", 0.6
                out.evidence = [
                    {
                        "skill": best[1].name,
                        "related_to": req.value,
                        "evidence": best[1].evidence[:1],
                        "document_id": str(best[1].document_id) if best[1].document_id else None,
                    }
                ]
    elif req.kind == JobRequirement.Kind.EXPERIENCE:
        need = (req.min_years or 0) * 12
        if c.total_experience_months >= need:
            out.status, out.credit = "matched", 1.0
        elif need and c.total_experience_months >= need * 0.75:
            out.status, out.credit = "related", 0.5
        out.evidence = [{"total_months": c.total_experience_months}]
    elif req.kind == JobRequirement.Kind.EDUCATION:
        want = req.value if req.value in LEVEL_ORDER else "bachelor"
        best_level: int = max(
            (LEVEL_ORDER.index(e.degree_level) for e in edu if e.degree_level in LEVEL_ORDER),
            default=-1,
        )
        if best_level >= LEVEL_ORDER.index(want):
            out.status, out.credit = "matched", 1.0
            out.evidence = [{"degree_level": LEVEL_ORDER[best_level]}]
    elif req.kind == JobRequirement.Kind.CERTIFICATION:
        hit_cert = max(
            certs,
            default=None,
            key=lambda x: fuzz.token_set_ratio(x.name.lower(), req.value.lower()),
        )
        if hit_cert and fuzz.token_set_ratio(hit_cert.name.lower(), req.value.lower()) >= 85:
            out.status, out.credit = "matched", 1.0
            out.evidence = [{"certification": hit_cert.name}]
    else:  # keyword
        needle = req.value.lower()
        for e in exps:
            if needle in f"{e.title} {e.description}".lower():
                out.status, out.credit = "matched", 1.0
                out.evidence = [{"experience_id": str(e.pk), "title": e.title}]
                break
    return out


def score_candidate(
    c: Candidate,
    *,
    requirements: list[JobRequirement],
    job_title: str,
    job_min_years: float | None,
    job_vector: list[float] | None,
    exp_vectors: dict[str, list[float]],
    semantic: float,
    weights: dict[str, float],
    must_have_mode: str,
) -> BaselineScore:
    skills = list(CandidateSkill.objects.for_org(c.org_id).filter(candidate=c))
    edu = list(Education.objects.for_org(c.org_id).filter(candidate=c))
    certs = list(Certification.objects.for_org(c.org_id).filter(candidate=c))
    exps = list(Experience.objects.for_org(c.org_id).filter(candidate=c))
    outcomes = [_evaluate_requirement(r, c, skills, edu, certs, exps) for r in requirements]
    total_w = sum(r.weight for r in requirements) or 1.0
    req_score = (
        sum(o.credit * r.weight for o, r in zip(outcomes, requirements, strict=True)) / total_w
        if requirements
        else 0.0
    )

    job_norm = normalize_title(job_title).lower()
    relevant: list[dict[str, Any]] = []
    for e in exps:
        title_sim = fuzz.token_set_ratio(job_norm, (e.normalized_title or e.title).lower())
        cos = (
            _cosine(job_vector, exp_vectors[str(e.pk)])
            if job_vector and str(e.pk) in exp_vectors
            else 0.0
        )
        if title_sim >= RELEVANT_TITLE_RATIO or cos >= RELEVANT_COSINE:
            relevant.append(
                {
                    "experience_id": str(e.pk),
                    "title": e.title,
                    "company": e.company,
                    "months": e.months,
                    "title_similarity": title_sim,
                    "cosine": round(cos, 3),
                }
            )
    need_months = max(
        [(job_min_years or 0) * 12]
        + [(r.min_years or 0) * 12 for r in requirements if r.kind == "experience"]
    )
    relevant_months = sum(x["months"] or 0 for x in relevant)
    exp_score = (
        min(1.0, relevant_months / need_months) if need_months else (1.0 if relevant else 0.0)
    )
    title_score = (
        max(
            (fuzz.token_set_ratio(job_norm, (e.normalized_title or e.title).lower()) for e in exps),
            default=0,
        )
        / 100
    )

    components = {
        "requirements": round(req_score, 4),
        "experience": round(exp_score, 4),
        "semantic": round(semantic, 4),
        "title": round(title_score, 4),
    }
    score = sum(components[k] * weights.get(k, 0.0) for k in components) / (
        sum(weights.values()) or 1.0
    )
    missing_must = [o.value for o in outcomes if o.importance == "must" and o.status == "missing"]
    if must_have_mode == "penalize":
        score *= MISSING_MUST_PENALTY ** len(missing_must)
    return BaselineScore(round(score, 4), components, outcomes, missing_must, relevant)
