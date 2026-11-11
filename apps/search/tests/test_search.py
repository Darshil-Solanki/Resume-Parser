from datetime import timedelta
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.candidates.models import Candidate
from apps.candidates.services import delete_child
from apps.core.models import OutboxEvent
from apps.documents import services as doc_services
from apps.search import query_parser
from apps.search.services import hybrid_search, rrf
from apps.search.tasks import relay_outbox
from apps.search.vector import VectorStoreUnavailableError, get_repository
from tests.fixtures import files

pytestmark = pytest.mark.django_db

BACKEND = files.RESUME_TEXT
FRONTEND = """Mia Laurent
mia.laurent@example.com | +44 20 7946 0958 | London, UK
Experience
Senior Frontend Engineer, Pixelworks, Mar 2019 - Present
Built React and TypeScript design systems with Storybook and Jest.
Education
BA Design, Arts University, 2012 - 2015
Skills
React, TypeScript, CSS, Figma, Accessibility"""
DATA = """Ken Watanabe
ken.w@example.com | Toronto, Canada
Experience
Data Scientist, Quantis, 2021 - Present
Trained PyTorch NLP models; pandas and SQL pipelines in Airflow.
Education
M.Sc. Statistics, University of Toronto, 2018 - 2020
Skills
Python, PyTorch, pandas, SQL, Airflow, Statistics"""


@pytest.fixture(autouse=True, params=["qdrant", "sqlite"])
def vector_backend(request, settings):
    """Every test in this module runs against both vector backends."""
    settings.VECTOR_BACKEND = request.param
    return request.param


@pytest.fixture
def recruiter(member_factory):
    return member_factory(role=Role.RECRUITER)


@pytest.fixture
def pool(recruiter, django_capture_on_commit_callbacks):
    out = {}
    for key, text in (("backend", BACKEND), ("frontend", FRONTEND), ("data", DATA)):
        with django_capture_on_commit_callbacks(execute=True):
            r = doc_services.ingest_file(
                org=recruiter.org, filename=f"{key}.txt", data=text.encode(), legal_basis="consent"
            )
        r.document.refresh_from_db()
        out[key] = Candidate.all_objects.get(pk=r.document.candidate_id)
    return out


def test_outbox_delivers_chunks_to_qdrant(pool, recruiter):
    assert not OutboxEvent.objects.filter(processed_at__isnull=True).exists()
    repo = get_repository()
    backend = pool["backend"]
    before = repo.count(recruiter.org_id)
    assert before >= 3 * 3  # summary + experiences + education per candidate
    exp = backend.experiences.first()
    delete_child(backend, "experience", exp.pk, recruiter.user)
    relay_outbox()
    assert repo.count(recruiter.org_id) == before - 1


def test_keyword_semantic_and_hybrid(pool, recruiter):
    org = recruiter.org
    kw = hybrid_search(org, q="Django", mode="keyword")
    assert kw.hits[0].candidate == pool["backend"]
    sem = hybrid_search(org, q="machine learning models for natural language", mode="semantic")
    assert sem.hits[0].candidate == pool["data"]
    hyb = hybrid_search(org, q="React TypeScript design systems")
    assert hyb.hits[0].candidate == pool["frontend"]
    assert set(hyb.hits[0].legs) == {"keyword", "semantic"}


def test_structured_filters_apply_to_both_legs(pool, recruiter):
    from apps.taxonomy.services import canonicalize

    res = hybrid_search(
        recruiter.org,
        q="engineer",
        filters={"skills_all": [canonicalize("Python")], "min_years": 6.5},
    )
    assert {h.candidate for h in res.hits} == {pool["backend"]}


def test_other_tenants_never_returned(
    pool, member_factory, other_org, django_capture_on_commit_callbacks
):
    other = member_factory(organization=other_org)
    with django_capture_on_commit_callbacks(execute=True):
        doc_services.ingest_file(
            org=other_org, filename="x.txt", data=BACKEND.encode(), legal_basis="consent"
        )
    for mode in ("keyword", "semantic", "hybrid"):
        res = hybrid_search(other_org, q="Django Python engineer", mode=mode)
        assert all(h.candidate.org_id == other_org.pk for h in res.hits)
        assert len(res.hits) == 1
    assert other.org_id == other_org.pk


def test_degraded_mode_when_qdrant_down(pool, recruiter):
    with mock.patch.object(
        type(get_repository()), "search", side_effect=VectorStoreUnavailableError("down")
    ):
        res = hybrid_search(recruiter.org, q="Django", mode="hybrid")
    assert res.degraded and res.mode == "keyword"
    assert res.hits[0].candidate == pool["backend"]


def test_relay_backs_off_on_failure(pool, recruiter):
    OutboxEvent.objects.create(
        org_id=recruiter.org_id,
        aggregate_type="candidate",
        aggregate_id=pool["data"].pk,
        event_type="upsert",
    )
    with mock.patch.object(
        type(get_repository()), "upsert_candidate", side_effect=VectorStoreUnavailableError("down")
    ):
        assert relay_outbox() == 0
    e = OutboxEvent.objects.get(processed_at__isnull=True)
    assert e.attempts == 1 and e.available_at > timezone.now()
    OutboxEvent.objects.filter(pk=e.pk).update(available_at=timezone.now() - timedelta(seconds=1))
    assert relay_outbox() == 1


def test_rrf():
    scores = rrf([["a", "b", "c"], ["c", "a"]], k=60)
    assert sorted(scores, key=lambda x: -scores[x]) == ["a", "c", "b"]


def test_query_parser_rules(settings):
    settings.LLM_PROVIDER = "none"
    i, parser, warnings = query_parser.interpret(
        "backend engineers with Django and AWS, 4+ years, in Germany"
    )
    assert parser == "rules" and not warnings
    assert set(i.skills_all) == {"Django", "AWS"}
    assert i.min_years == 4 and i.country == "Germany"
    i, _, _ = query_parser.interpret("React or Vue developer with a master's degree")
    assert set(i.skills_any) == {"React", "Vue"} and i.degree_level == "master"


def test_query_parser_strips_protected_attributes(settings):
    settings.LLM_PROVIDER = "none"
    i, _, warnings = query_parser.interpret("young male Python developer under 30")
    assert warnings
    assert i.skills_all == ["Python"]
    assert "male" not in i.residual_text and "young" not in i.residual_text


class TestViews:
    def test_search_page_interprets_query_into_chips(self, pool, recruiter, client_for):
        c = client_for(recruiter.user)
        body = c.get(
            reverse("web:search"), {"q": "Django engineers 5+ years", "interpret": "1"}
        ).content.decode()
        assert 'value="Django"' in body and 'value="5.0"' in body
        assert "Jordan Rivera" in body and "Mia Laurent" not in body

    def test_htmx_filter_partial_and_saved_search(self, pool, recruiter, client_for):
        c = client_for(recruiter.user)
        resp = c.get(
            reverse("web:search"),
            {"skills_all": "React"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="search-results",
        )
        body = resp.content.decode()
        assert "<html" not in body and "Mia Laurent" in body and "Jordan" not in body
        c.post(
            reverse("web:save_search"), {"name": "React folks", "querystring": "skills_all=React"}
        )
        assert "React folks" in c.get(reverse("web:search")).content.decode()


def test_parse_query_extracts_years(pool, recruiter):
    from apps.search import query_parser

    interpretation, _, _ = query_parser.interpret("Kubernetes 3 years")
    assert interpretation.min_years == 3


def test_reindex_rebuilds_index(pool, recruiter, capsys, vector_backend):
    from django.core.management import call_command

    before = get_repository().count(recruiter.org_id)
    call_command("reindex_qdrant")
    out = capsys.readouterr().out
    if vector_backend == "qdrant":
        assert "alias candidate_chunks -> candidate_chunks_v" in out
    else:
        assert "Indexed 3 candidates" in out
    assert get_repository().count(recruiter.org_id) == before
    res = hybrid_search(recruiter.org, q="machine learning models", mode="semantic")
    assert res.hits[0].candidate == pool["data"]


def test_rerank_reorders_top_results(pool, recruiter):
    res = hybrid_search(
        recruiter.org, q="Storybook Jest design systems", mode="hybrid", rerank=True
    )
    assert res.hits[0].candidate == pool["frontend"]


def test_vector_writes_invalidate_cached_search(pool, recruiter):
    """The database backend caches each org's matrix per process; writes must invalidate it."""
    org = recruiter.org
    first = hybrid_search(org, q="machine learning models for natural language", mode="semantic")
    assert first.hits[0].candidate == pool["data"]
    get_repository().delete_candidate(org.pk, pool["data"].pk)
    again = hybrid_search(org, q="machine learning models for natural language", mode="semantic")
    assert pool["data"] not in [h.candidate for h in again.hits]
    get_repository().upsert_candidate(pool["data"])
    back = hybrid_search(org, q="machine learning models for natural language", mode="semantic")
    assert back.hits[0].candidate == pool["data"]
