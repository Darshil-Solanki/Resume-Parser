"""AI-generated ranking (ADR-0006): Gemini assesses ONE blinded candidate card at a time
against confirmed requirements on an absolute rubric. Outputs are validated before use."""

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from apps.ai.clients import LLMClient
from apps.ai.safety import wrap_untrusted
from apps.parsing.evidence import locate
from apps.search.query_parser import PROTECTED

PROMPT_VERSION = "rank_v1"
SYSTEM = (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.txt").read_text()
VERDICT_CREDIT = {"met": 1.0, "partial": 0.5, "not_met": 0.0, "unknown": 0.0}
DISAGREEMENT_POINTS = 30
DISAGREEMENT_RANKS = 10
UNSTABLE_SPREAD = 10


class RequirementVerdict(BaseModel):
    requirement_id: str
    verdict: Literal["met", "partial", "not_met", "unknown"]
    rationale: str = Field("", description="One sentence, citing the card")
    evidence_quotes: list[str] = Field(
        default_factory=list, description="Verbatim quotes copied from the card"
    )


class CandidateAssessment(BaseModel):
    alias: str
    overall_score: int = Field(ge=0, le=100)
    confidence: Literal["low", "medium", "high"]
    requirements: list[RequirementVerdict] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    summary: str = Field("", description="At most 60 words")


def build_prompt(job: dict[str, Any], requirements: list[dict[str, Any]], card: str) -> str:
    def line(r: dict[str, Any]) -> str:
        years = f" (min {r['min_years']} years)" if r.get("min_years") else ""
        tag = "MUST" if r["importance"] == "must" else "NICE"
        return f"- id={r['id']} [{tag}] {r['kind']}: {r['value']}{years}"

    req_lines = "\n".join(line(r) for r in requirements)
    return (
        f"JOB TITLE: {job['title']}\n"
        f"JOB SUMMARY:\n{wrap_untrusted('job', job['description'][:4000])}\n\n"
        f"CONFIRMED REQUIREMENTS:\n{req_lines}\n\n"
        f"CANDIDATE CARD:\n{wrap_untrusted('card', card)}"
    )


def assess(
    llm: LLMClient,
    *,
    job: dict[str, Any],
    requirements: list[dict[str, Any]],
    card: str,
    org_id: Any,
) -> CandidateAssessment:
    return llm.structured(
        feature="rank",
        prompt_version=PROMPT_VERSION,
        system=SYSTEM,
        prompt=build_prompt(job, requirements, card),
        schema=CandidateAssessment,
        org_id=org_id,
    )


def _redact_protected(text: str) -> tuple[str, bool]:
    if PROTECTED.search(text):
        return PROTECTED.sub("[removed]", text), True
    return text, False


def validate(
    a: CandidateAssessment, *, card: str, requirements: list[dict[str, Any]]
) -> tuple[dict[str, Any], float, list[str]]:
    """Verify every evidence quote against the card, enforce rubric rules, scrub protected
    attribute mentions. Returns (validated_output, final_score, flags)."""
    flags: list[str] = []
    by_id = {r["id"]: r for r in requirements}
    verdicts: dict[str, dict[str, Any]] = {}
    for v in a.requirements:
        if v.requirement_id not in by_id or v.requirement_id in verdicts:
            continue
        verified = []
        for q in v.evidence_quotes[:5]:
            span = locate(q, card)
            if span is not None:
                verified.append(span.quote)
            else:
                flags.append("unverified_evidence")
        verdict = v.verdict
        if verdict in {"met", "partial"} and not verified:
            verdict = "unknown"  # a claim without verified evidence counts for nothing
            flags.append("unverified_evidence")
        rationale, hit = _redact_protected(v.rationale[:400])
        if hit:
            flags.append("protected_attr_mention")
        verdicts[v.requirement_id] = {
            "requirement_id": v.requirement_id,
            "verdict": verdict,
            "model_verdict": v.verdict,
            "rationale": rationale,
            "evidence_quotes": verified,
        }
    for rid in by_id:  # requirements the model skipped
        verdicts.setdefault(
            rid,
            {
                "requirement_id": rid,
                "verdict": "unknown",
                "model_verdict": None,
                "rationale": "Not assessed.",
                "evidence_quotes": [],
            },
        )
    text_fields = {}
    for key in ("strengths", "gaps"):
        cleaned = []
        for item in getattr(a, key)[:6]:
            t, hit = _redact_protected(item[:200])
            if hit:
                flags.append("protected_attr_mention")
            cleaned.append(t)
        text_fields[key] = cleaned
    summary, hit = _redact_protected(" ".join(a.summary.split()[:60]))
    if hit:
        flags.append("protected_attr_mention")

    total_w = sum(r["weight"] for r in requirements) or 1.0
    rubric = (
        100
        * sum(VERDICT_CREDIT[verdicts[r["id"]]["verdict"]] * r["weight"] for r in requirements)
        / total_w
    )
    score = float(a.overall_score)
    if "unverified_evidence" in flags:
        score = min(score, round(rubric))
    musts_met = all(
        verdicts[r["id"]]["verdict"] == "met" for r in requirements if r["importance"] == "must"
    )
    if not musts_met:
        score = min(score, 89)  # rubric: 90+ requires every must-have met with evidence
    return (
        {
            "alias": a.alias,
            "overall_score_model": a.overall_score,
            "confidence": a.confidence,
            "requirements": list(verdicts.values()),
            "summary": summary,
            "rubric_score": round(rubric, 1),
            **text_fields,
        },
        round(score, 1),
        sorted(set(flags)),
    )
