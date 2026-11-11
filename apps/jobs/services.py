"""Job descriptions and requirement suggestions (AI suggests, a human confirms)."""

import re
from pathlib import Path
from typing import Any, Literal

from django.db import transaction
from pydantic import BaseModel, Field

from apps.accounts.models import Organization, User
from apps.ai.clients import LLMUnavailableError, get_llm
from apps.ai.safety import wrap_untrusted
from apps.compliance.services import record_event
from apps.jobs.models import JobDescription, JobRequirement
from apps.parsing.normalize import DEGREE_LEVELS
from apps.search.query_parser import PROTECTED
from apps.taxonomy.services import canonicalize, find_skills, skill_name

PROMPT_VERSION = "jd_requirements_v1"
SYSTEM = (Path(__file__).parent / "prompts.txt").read_text()
_NICE_MARKERS = re.compile(
    r"\b(nice to have|bonus|plus|preferred|desirable|ideally|a plus)\b", re.I
)
_MUST_MARKERS = re.compile(
    r"\b(required|requirements|must|need|essential|you have|"
    r"what you bring|qualifications)\b",
    re.I,
)


class SuggestedRequirement(BaseModel):
    kind: Literal["skill", "experience", "education", "certification", "keyword"]
    value: str
    importance: Literal["must", "nice"] = "nice"
    min_years: float | None = None


class RequirementSuggestions(BaseModel):
    requirements: list[SuggestedRequirement] = Field(default_factory=list)


def _rules_suggest(text: str) -> RequirementSuggestions:
    out: list[SuggestedRequirement] = []
    seen: set[str] = set()
    importance: Literal["must", "nice"] = "must"
    for line in text.split("\n"):
        if _NICE_MARKERS.search(line):
            importance = "nice"
        elif _MUST_MARKERS.search(line):
            importance = "must"
        for m in find_skills(line):
            name = skill_name(m.skill_id)
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            years = re.search(
                rf"(\d+)\+?\s*(?:years?|yrs?)[^.\n]*{re.escape(m.text)}|"
                rf"{re.escape(m.text)}[^.\n]*?(\d+)\+?\s*(?:years?|yrs?)",
                line,
                re.I,
            )
            min_years = float(years.group(1) or years.group(2)) if years else None
            line_importance: Literal["must", "nice"] = (
                "nice" if _NICE_MARKERS.search(line) else importance
            )
            out.append(
                SuggestedRequirement(
                    kind="skill", value=name, importance=line_importance, min_years=min_years
                )
            )
    if ym := re.search(
        r"(\d+)\+?\s*(?:years?|yrs?)(?: of)? (?:professional |relevant |industry )?"
        r"experience",
        text,
        re.I,
    ):
        out.append(
            SuggestedRequirement(
                kind="experience",
                value=f"{ym.group(1)}+ years",
                importance="must",
                min_years=float(ym.group(1)),
            )
        )
    for level, pattern in DEGREE_LEVELS:
        if re.search(rf"({pattern})('s)? degree|degree in", text, re.I) and re.search(
            pattern, text, re.I
        ):
            out.append(SuggestedRequirement(kind="education", value=level, importance="nice"))
            break
    return RequirementSuggestions(requirements=out)


def suggest_requirements(job: JobDescription, *, actor: User | None = None) -> list[JobRequirement]:
    """Replace unconfirmed suggestions with fresh ones. Confirmed/human rows are kept."""
    llm = get_llm(job.org)
    origin = "rules_suggested"
    suggestions = _rules_suggest(job.description)
    if llm.enabled:
        try:
            suggestions = llm.structured(
                feature="jd_requirements",
                prompt_version=PROMPT_VERSION,
                system=SYSTEM,
                prompt=wrap_untrusted("job", f"{job.title}\n\n{job.description}"),
                schema=RequirementSuggestions,
                org_id=job.org_id,
            )
            origin = "ai_suggested"
        except LLMUnavailableError:
            pass
    with transaction.atomic():
        JobRequirement.objects.for_org(job.org_id).filter(job=job, confirmed=False).delete()
        existing = {
            (r.kind, r.value.lower())
            for r in JobRequirement.objects.for_org(job.org_id).filter(job=job)
        }
        created = []
        for i, s in enumerate(suggestions.requirements):
            if PROTECTED.search(s.value) or (s.kind, s.value.lower()) in existing:
                continue  # never suggest protected-attribute criteria
            existing.add((s.kind, s.value.lower()))
            created.append(
                JobRequirement.all_objects.create(
                    org_id=job.org_id,
                    job=job,
                    kind=s.kind,
                    value=s.value[:200],
                    skill_id=canonicalize(s.value) if s.kind == "skill" else None,
                    importance=s.importance,
                    min_years=s.min_years,
                    weight=2.0 if s.importance == "must" else 1.0,
                    origin=origin,
                    confirmed=False,
                    ordinal=100 + i,
                )
            )
        record_event(
            org=job.org_id,
            actor=actor,
            action="job.requirements_suggested",
            target=job,
            metadata={"origin": origin, "count": len(created)},
        )
    return created


@transaction.atomic
def create_job(*, org: Organization, user: User, **fields: Any) -> JobDescription:
    job = JobDescription.all_objects.create(org=org, created_by=user, **fields)
    record_event(org=org, actor=user, action="job.created", target=job)
    return job


JOB_EDITABLE_FIELDS = ("title", "description", "location", "remote_policy", "min_years", "status")


def update_job(job: JobDescription, *, user: User, **fields: Any) -> JobDescription:
    changed = sorted(
        k for k, v in fields.items() if k in JOB_EDITABLE_FIELDS and getattr(job, k) != v
    )
    for k in changed:
        setattr(job, k, fields[k])
    if changed:
        job.save(update_fields=[*changed, "updated_at"])
        record_event(
            org=job.org_id,
            actor=user,
            action="job.updated",
            target=job,
            metadata={"fields": changed},
        )
    return job


@transaction.atomic
def save_requirement(
    job: JobDescription,
    *,
    user: User,
    data: dict[str, Any],
    requirement: JobRequirement | None = None,
) -> JobRequirement:
    if PROTECTED.search(str(data.get("value", ""))):
        raise ValueError("Requirements about protected characteristics are not allowed.")
    req = requirement or JobRequirement(org_id=job.org_id, job=job, origin="human")
    for k in ("kind", "value", "importance", "min_years", "weight"):
        if k in data:
            setattr(req, k, data[k])
    req.skill_id = canonicalize(req.value) if req.kind == "skill" else None
    req.confirmed = True
    req.save()
    record_event(
        org=job.org_id,
        actor=user,
        action="job.requirement_saved",
        target=job,
        metadata={"requirement_id": str(req.pk), "kind": req.kind},
    )
    return req


@transaction.atomic
def confirm_all(job: JobDescription, user: User) -> int:
    n = (
        JobRequirement.objects.for_org(job.org_id)
        .filter(job=job, confirmed=False)
        .update(confirmed=True)
    )
    record_event(
        org=job.org_id,
        actor=user,
        action="job.requirements_confirmed",
        target=job,
        metadata={"count": n},
    )
    return n


def visible_jobs(org: Organization, user: User, membership: Any) -> Any:
    from apps.accounts.models import Role

    qs = JobDescription.objects.for_org(org)
    if membership.role == Role.HIRING_MANAGER:
        qs = qs.filter(access__user=user)
    return qs
