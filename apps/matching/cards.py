"""Blinded candidate cards: the ONLY candidate representation the AI ranker ever sees.

Built from parsed, normalized fields (never raw resume text, so hidden text cannot leak in).
Excluded by construction: name, contact details, photo, address, institution names,
graduation/start years of education, candidate id. Instruction-like phrases are neutralized.
"""

from apps.ai.safety import neutralize
from apps.candidates.models import Candidate, CandidateSkill, Certification, Education, Experience


def _duration(months: int | None) -> str:
    if not months:
        return "duration unknown"
    years, rem = divmod(months, 12)
    return f"{years}y {rem}m" if years else f"{rem}m"


def build_card(c: Candidate, alias: str) -> str:
    exps = list(Experience.objects.for_org(c.org_id).filter(candidate=c).order_by("ordinal"))
    skills = sorted(
        set(
            CandidateSkill.objects.for_org(c.org_id)
            .filter(candidate=c)
            .values_list("name", flat=True)
        ),
        key=str.lower,
    )
    edu = list(Education.objects.for_org(c.org_id).filter(candidate=c))
    certs = list(
        Certification.objects.for_org(c.org_id).filter(candidate=c).values_list("name", flat=True)
    )
    lines = [f"Candidate {alias}", f"Total experience: {_duration(c.total_experience_months)}"]
    if c.headline:
        lines.append(f"Headline: {neutralize(c.headline)}")
    lines.append("Experience:")
    for e in exps:
        current = " (current)" if e.is_current else ""
        lines.append(
            f"- {neutralize(e.title)} at {neutralize(e.company or 'unknown company')}, "
            f"{_duration(e.months)}{current}"
        )
        for bullet in [b.strip() for b in e.description.split("\n") if b.strip()][:8]:
            lines.append(f"  * {neutralize(bullet)[:300]}")
    if not exps:
        lines.append("- none listed")
    lines.append(f"Skills: {', '.join(neutralize(s) for s in skills) or 'none listed'}")
    if edu:
        lines.append(
            "Education: "
            + "; ".join(
                f"{e.degree_level or 'other'}{(' in ' + neutralize(e.field)) if e.field else ''}"
                for e in edu
            )
        )
    if certs:
        lines.append(f"Certifications: {', '.join(neutralize(x) for x in certs)}")
    return "\n".join(lines)
