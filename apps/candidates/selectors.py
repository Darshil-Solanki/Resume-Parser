import math
from typing import Any

from django.db.models import Prefetch, Q, QuerySet
from django.utils.dateparse import parse_date

from apps.accounts.models import Organization
from apps.candidates.models import (
    Candidate,
    CandidateSkill,
    Certification,
    CorrectionLog,
    Education,
    Experience,
    MergeSuggestion,
)
from apps.documents.models import Document, ExtractedText


def years_to_months(value: Any) -> int | None:
    """Filter input (str/float, possibly junk) -> months, or None if absent/invalid."""
    try:
        years = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(years) or years < 0:
        return None
    return int(min(years, 80) * 12)


def org_candidates(
    org: Organization, *, filters: dict[str, Any] | None = None
) -> QuerySet[Candidate]:
    f = filters or {}
    qs = Candidate.objects.for_org(org).exclude(status=Candidate.Status.PENDING_DELETION)
    if f.get("needs_review"):
        qs = qs.filter(needs_review=True)
    for skill_id in f.get("skills_all") or []:
        qs = qs.filter(skills__skill_id=skill_id)
    if f.get("skills_any"):
        qs = qs.filter(skills__skill_id__in=f["skills_any"])
    if (lo := years_to_months(f.get("min_years"))) is not None and f.get("min_years"):
        qs = qs.filter(total_experience_months__gte=lo)
    if (hi := years_to_months(f.get("max_years"))) is not None and f.get("max_years"):
        qs = qs.filter(total_experience_months__lte=hi)
    if f.get("country"):
        qs = qs.filter(location_country__iexact=f["country"])
    if f.get("city"):
        qs = qs.filter(location_city__icontains=f["city"])
    if f.get("title"):
        qs = qs.filter(
            Q(current_title__icontains=f["title"]) | Q(experiences__title__icontains=f["title"])
        )
    if f.get("degree_level"):
        from apps.parsing.normalize import DEGREE_LEVELS

        order = [lvl for lvl, _ in reversed(DEGREE_LEVELS)]
        if f["degree_level"] in order:
            qs = qs.filter(highest_degree_level__in=order[order.index(f["degree_level"]) :])
    if f.get("source"):
        qs = qs.filter(documents__source=f["source"])
    if f.get("updated_after"):
        try:
            since = parse_date(str(f["updated_after"]))
        except ValueError:
            since = None
        if since is not None:
            qs = qs.filter(last_activity_at__date__gte=since)
    return qs.distinct()


def candidate_detail(org: Organization, candidate_id: Any) -> Candidate | None:
    return (
        Candidate.objects.for_org(org)
        .filter(pk=candidate_id)
        .prefetch_related(
            Prefetch(
                "experiences", queryset=Experience.all_objects.order_by("ordinal", "-start_year")
            ),
            Prefetch("education", queryset=Education.all_objects.order_by("-end_year")),
            Prefetch("skills", queryset=CandidateSkill.all_objects.order_by("name")),
            Prefetch("certifications", queryset=Certification.all_objects.all()),
        )
        .first()
    )


def candidate_sources(c: Candidate) -> list[tuple[Document, ExtractedText | None]]:
    docs = list(Document.objects.for_org(c.org_id).filter(candidate=c).order_by("-created_at"))
    texts = {
        t.document_id: t for t in ExtractedText.objects.for_org(c.org_id).filter(document__in=docs)
    }
    return [(d, texts.get(d.pk)) for d in docs]


def candidate_history(c: Candidate) -> QuerySet[CorrectionLog]:
    return (
        CorrectionLog.objects.for_org(c.org_id)
        .filter(candidate=c)
        .select_related("edited_by")[:100]
    )


def open_merge_suggestions(org: Organization) -> QuerySet[MergeSuggestion]:
    return (
        MergeSuggestion.objects.for_org(org)
        .filter(status=MergeSuggestion.Status.OPEN)
        .select_related("candidate_a", "candidate_b")
    )


def review_queue(org: Organization) -> QuerySet[Candidate]:
    return org_candidates(org, filters={"needs_review": True}).order_by(
        "parse_confidence", "-last_activity_at"
    )
