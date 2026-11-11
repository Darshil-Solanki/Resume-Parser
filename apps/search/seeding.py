"""Bulk-create synthetic candidates (no LLM, no documents) for evals and load tests."""

from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.candidates.models import Candidate, CandidateSkill, Education, Experience
from apps.core import crypto
from apps.search.services import refresh_search_vector
from apps.taxonomy.services import canonicalize, find_skills
from evals.generators.synthetic import TruthResume, generate

TRACK_BLURBS = {
    "backend": "Designs and operates server-side services and APIs.",
    "frontend": "Builds accessible, responsive user interfaces.",
    "data": "Turns data into models, forecasts and business insight.",
    "devops": "Automates infrastructure, deployments and reliability.",
}


@transaction.atomic
def create_candidate(org: Any, t: TruthResume) -> Candidate:
    now = timezone.now()
    months = 0
    for e in t.experiences:
        end = (2026, 10) if e.end is None else e.end
        months += (end[0] * 12 + end[1]) - (e.start[0] * 12 + e.start[1]) + 1
    c = Candidate.all_objects.create(
        org=org,
        full_name=t.name,
        current_title=t.experiences[0].title,
        headline=f"{t.experiences[0].title}. {TRACK_BLURBS[t.track]}",
        location_city=t.city,
        location_country=t.country,
        total_experience_months=months,
        highest_degree_level=t.degree_level,
        legal_basis="consent",
        parser="synthetic",
        email_hashes=[crypto.blind_index(t.email)],
        email_ciphertexts=[crypto.encrypt_field(t.email)],
        retention_until=now + timedelta(days=180),
        last_activity_at=now,
        parse_confidence=1.0,
    )
    for i, e in enumerate(t.experiences):
        desc = f"Delivered projects using {', '.join(e.skills)}."
        Experience.all_objects.create(
            org=org,
            candidate=c,
            title=e.title,
            company=e.company,
            ordinal=i,
            start_year=e.start[0],
            start_month=e.start[1],
            end_year=e.end[0] if e.end else None,
            end_month=e.end[1] if e.end else None,
            is_current=e.end is None,
            description=desc,
            skill_ids=sorted({m.skill_id for m in find_skills(desc)}),
        )
    Education.all_objects.create(
        org=org,
        candidate=c,
        institution=t.institution,
        degree=t.degree,
        field=t.field_of_study,
        degree_level=t.degree_level,
        end_year=t.grad_year,
    )
    CandidateSkill.all_objects.bulk_create(
        [CandidateSkill(org=org, candidate=c, name=s, skill_id=canonicalize(s)) for s in t.skills]
    )
    refresh_search_vector(c)
    return c


def seed(
    org: Any, n: int, seed_value: int = 7, index_vectors: bool = True, batch: int = 64
) -> list[tuple[Candidate, TruthResume]]:
    from apps.search.vector import get_repository

    out = []
    repo = get_repository() if index_vectors else None
    for t in generate(n, seed_value):
        c = create_candidate(org, t)
        if repo is not None:
            repo.upsert_candidate(c)
        out.append((c, t))
    return out
