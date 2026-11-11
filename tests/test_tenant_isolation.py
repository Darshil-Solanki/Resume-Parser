"""Cross-tenant isolation scaffold.

Every URL pattern that takes an object id must be registered in ``OBJECT_FACTORIES`` with a
function that creates that object in *another* org. The test then asserts a fully privileged
member of the first org gets 404 for it. Adding a new id-bearing route without registering
it here fails ``test_every_object_route_is_covered``.
"""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from apps.accounts.models import Role
from apps.accounts.tests.factories import MembershipFactory

pytestmark = pytest.mark.django_db


# url name -> (kwarg name, factory(other_org) -> object id, HTTP method)
def _doc(org):
    from apps.documents.services import ingest_file
    from tests.fixtures.files import make_pdf

    return ingest_file(
        org=org, filename="x.pdf", data=make_pdf(), legal_basis="consent"
    ).document.pk


def _cand(org):
    from django.utils import timezone

    from apps.candidates.models import Candidate

    return Candidate.all_objects.create(
        org=org,
        legal_basis="consent",
        retention_until=timezone.now(),
        last_activity_at=timezone.now(),
    ).pk


def _child(kind):
    def make(org):
        from apps.candidates.models import CandidateSkill

        c = _cand(org)
        return CandidateSkill.all_objects.create(org=org, candidate_id=c, name="x").pk

    return make


def _merge(org):
    from apps.candidates.models import MergeSuggestion

    return MergeSuggestion.all_objects.create(
        org=org, candidate_a_id=_cand(org), candidate_b_id=_cand(org), reason="t", score=1
    ).pk


def _saved(org):
    from apps.accounts.tests.factories import UserFactory
    from apps.search.models import SavedSearch

    return SavedSearch.all_objects.create(org=org, user=UserFactory(), name="s").pk


def _job(org):
    from apps.jobs.models import JobDescription

    return JobDescription.all_objects.create(org=org, title="j", description="d").pk


def _run(org):
    from apps.matching.models import MatchRun

    return MatchRun.all_objects.create(org=org, job_id=_job(org), ranking_version="x").pk


def _result(org):
    from apps.matching.models import MatchResult

    return MatchResult.all_objects.create(
        org=org, run_id=_run(org), candidate_id=_cand(org), alias="C-001", baseline_score=0
    ).pk


def _req(org):
    from apps.jobs.models import JobRequirement

    return JobRequirement.all_objects.create(org=org, job_id=_job(org), kind="skill", value="x").pk


def _mailbox(org):
    from apps.integrations.models import InboundMailbox

    return InboundMailbox.all_objects.create(org=org).pk


def _conn(org):
    from apps.accounts.tests.factories import UserFactory
    from apps.integrations.models import EmailConnection

    return EmailConnection.all_objects.create(
        org=org, user=UserFactory(), account_email="x@gmail.com"
    ).pk


def _dsar(org):
    from django.utils import timezone

    from apps.compliance.models import DataSubjectRequest

    return DataSubjectRequest.objects.create(
        org_id=org.pk, candidate_id=_cand(org), kind="rectification", due_at=timezone.now()
    ).pk


def _entry(org):
    from apps.matching.models import PipelineEntry

    return PipelineEntry.all_objects.create(org=org, job_id=_job(org), candidate_id=_cand(org)).pk


OBJECT_FACTORIES = {
    "web:candidate_merge": ("candidate_id", _cand, "get"),
    "web:pipeline_entry": ("entry_id", _entry, "get"),
    "web:pipeline_move": ("entry_id", _entry, "post"),
    "web:pipeline_remove": ("entry_id", _entry, "post"),
    "web:dsar_rectify": ("candidate_id", _cand, "post"),
    "web:dsar_complete": ("request_id", _dsar, "post"),
    "web:gmail_label": ("connection_id", _conn, "get"),
    "web:gmail_disconnect": ("connection_id", _conn, "post"),
    "web:dsar_export": ("candidate_id", _cand, "post"),
    "web:dsar_erase": ("candidate_id", _cand, "post"),
    "web:mailbox_rotate": ("mailbox_id", _mailbox, "post"),
    **{
        f"web:{n}": ("job_id", _job, m)
        for n, m in [
            ("job_detail", "get"),
            ("job_edit", "get"),
            ("job_suggest", "post"),
            ("requirement_add", "post"),
            ("requirements_confirm", "post"),
            ("job_access", "post"),
            ("run_create", "post"),
        ]
    },
    "web:run_detail": ("run_id", _run, "get"),
    "web:run_resume": ("run_id", _run, "post"),
    "web:result_detail": ("result_id", _result, "get"),
    "web:result_feedback": ("result_id", _result, "post"),
    "web:delete_saved_search": ("search_id", _saved, "post"),
    "web:candidate_detail": ("candidate_id", _cand, "get"),
    "web:candidate_edit_fields": ("candidate_id", _cand, "post"),
    "web:candidate_mark_reviewed": ("candidate_id", _cand, "post"),
    "web:candidate_child_add": ("candidate_id", _cand, "post"),
    "web:merge_resolve": ("suggestion_id", _merge, "post"),
    "web:document_detail": ("document_id", _doc, "get"),
    "web:document_download": ("document_id", _doc, "get"),
    "web:document_reprocess": ("document_id", _doc, "post"),
    "web:document_delete": ("document_id", _doc, "post"),
    "web:member_role": ("membership_id", lambda o: MembershipFactory(org=o).pk, "post"),
    "web:member_remove": ("membership_id", lambda o: MembershipFactory(org=o).pk, "post"),
}

# Routes owned by third-party apps that take ids but are not tenant objects.
IGNORED_PREFIXES = ("admin:", "account_", "mfa_", "socialaccount")


def _walk(resolver: URLResolver, namespace: str = ""):
    for p in resolver.url_patterns:
        if isinstance(p, URLResolver):
            ns = f"{namespace}{p.namespace}:" if p.namespace else namespace
            yield from _walk(p, ns)
        elif isinstance(p, URLPattern) and p.name:
            yield f"{namespace}{p.name}", p


def _object_routes():
    for name, pattern in _walk(get_resolver()):
        converters = getattr(pattern.pattern, "converters", {})
        if converters and not name.startswith(IGNORED_PREFIXES):
            yield name


def test_every_object_route_is_covered():
    missing = sorted(set(_object_routes()) - set(OBJECT_FACTORIES) - set(MULTI_KWARG))
    assert not missing, f"Register these routes in OBJECT_FACTORIES: {missing}"


# Routes with more than one id: (kwargs factory) -> dict
def _job_req(o):
    from apps.jobs.models import JobRequirement

    rid = _req(o)
    return {"job_id": JobRequirement.all_objects.get(pk=rid).job_id, "requirement_id": rid}


MULTI_KWARG = {
    "web:requirement_edit": _job_req,
    "web:requirement_delete": _job_req,
    "web:candidate_child_edit": lambda o: {
        "candidate_id": _cand(o),
        "kind": "skill",
        "record_id": _child("skill")(o),
    },
    "web:candidate_child_delete": lambda o: {
        "candidate_id": _cand(o),
        "kind": "skill",
        "record_id": _child("skill")(o),
    },
}


@pytest.mark.parametrize("url_name", sorted(OBJECT_FACTORIES) + sorted(MULTI_KWARG))
def test_cross_org_object_access_is_404(url_name, member_factory, client_for, other_org):
    owner = member_factory(role=Role.OWNER)
    if url_name in MULTI_KWARG:
        url = reverse(url_name, kwargs=MULTI_KWARG[url_name](other_org))
        method = "post"
    else:
        kwarg, factory, method = OBJECT_FACTORIES[url_name]
        extra = {"kind": "skill"} if url_name == "web:candidate_child_add" else {}
        url = reverse(url_name, kwargs={kwarg: factory(other_org), **extra})
    resp = getattr(client_for(owner.user), method)(url, {"role": Role.RECRUITER})
    assert resp.status_code == 404
