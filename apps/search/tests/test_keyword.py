"""The keyword leg on each database engine (SQLite FTS5 by default, Postgres tsvector)."""

import pytest
from django.db import connection
from django.utils import timezone

from apps.candidates.models import Candidate, CandidateSkill
from apps.search import keyword
from apps.search.services import keyword_leg, refresh_search_vector

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("django aws", '"django" AND "aws"'),
        ("engineers with django", '"engineers" AND "django"'),
        ('"machine learning" python', '"machine learning" AND "python"'),
        ("go or rust", '("go") OR ("rust")'),
        ("python -java", '("python") NOT "java"'),
        ('c++ "NEAR(a b)" AND', '"c" AND "NEAR a b"'),
        ("-only", ""),
        ("the and of", ""),
    ],
)
def test_websearch_syntax_translates_to_safe_fts5(q, expected):
    assert keyword.to_fts5_query(q) == expected


def _candidate(org, *, title, skills):
    now = timezone.now()
    c = Candidate.all_objects.create(
        org=org,
        full_name="Pat Example",
        current_title=title,
        legal_basis="consent",
        retention_until=now,
        last_activity_at=now,
    )
    for name in skills:
        CandidateSkill.all_objects.create(org=org, candidate=c, name=name)
    refresh_search_vector(c)
    return c


def test_skills_outrank_free_text_and_tenants_stay_separate(org, other_org):
    strong = _candidate(org, title="Backend Engineer", skills=["Django", "PostgreSQL"])
    weak = _candidate(org, title="Django fan", skills=["Excel"])
    _candidate(other_org, title="Backend Engineer", skills=["Django"])
    ids = keyword_leg(org, "django", {}, 10)
    assert ids == [str(strong.pk), str(weak.pk)]
    assert keyword_leg(org, "kubernetes", {}, 10) == []


@pytest.mark.skipif(connection.vendor != "sqlite", reason="FTS5 table exists on SQLite only")
def test_deleting_candidate_removes_fts_row(org):
    c = _candidate(org, title="Data Engineer", skills=["Spark"])
    with connection.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {keyword.FTS_TABLE}")  # noqa: S608
        assert cur.fetchone()[0] == 1
        c.delete()
        cur.execute(f"SELECT count(*) FROM {keyword.FTS_TABLE}")  # noqa: S608
        assert cur.fetchone()[0] == 0
