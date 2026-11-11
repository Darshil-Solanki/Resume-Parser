"""Regression tests for the security and UI fixes listed in docs/changes.txt."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse

from apps.accounts.models import Role
from apps.core.net import client_ip
from apps.documents import services as doc_services
from apps.jobs.models import JobDescription, JobRequirement
from apps.matching import services as match_services

pytestmark = pytest.mark.django_db


def test_admin_login_goes_through_allauth(client):
    resp = client.get("/admin/login/")
    assert resp.status_code == 302
    assert resp["Location"].startswith(reverse("account_login"))


@pytest.mark.parametrize(
    ("count", "xff", "remote", "expected"),
    [
        (0, "1.2.3.4", "127.0.0.1", "127.0.0.1"),  # no proxy trusted: XFF ignored
        (1, "1.2.3.4", "127.0.0.1", "1.2.3.4"),
        (1, "6.6.6.6, 1.2.3.4", "127.0.0.1", "1.2.3.4"),  # spoofed left entry ignored
        (1, "", "10.0.0.5", "10.0.0.5"),
        (1, "not-an-ip", "127.0.0.1", None),
    ],
)
def test_client_ip_behind_proxy(settings, count, xff, remote, expected):
    settings.TRUSTED_PROXY_COUNT = count
    req = RequestFactory().get("/", HTTP_X_FORWARDED_FOR=xff, REMOTE_ADDR=remote)
    assert client_ip(req) == expected


def test_oversized_upload_is_rejected_without_reading(org, settings):
    settings.UPLOAD_MAX_BYTES = 10

    class Exploding(SimpleUploadedFile):
        def chunks(self, *a, **k):  # type: ignore[no-untyped-def]
            raise AssertionError("oversized upload must not be read")

    f = Exploding("cv.txt", b"x" * 100)
    [result] = doc_services.ingest_uploads(org=org, uploads=[f], legal_basis="consent", user=None)
    assert not result.ok and result.error_code == "too_large"


def test_dashboard_shows_real_counts(member_factory, client_for, org):
    from apps.jobs.services import create_job

    rec = member_factory()
    create_job(org=org, user=rec.user, title="Open role", description="x", status="open")
    create_job(org=org, user=rec.user, title="Draft role", description="x", status="draft")
    body = client_for(rec.user).get(reverse("web:dashboard")).content.decode()
    assert "Open jobs" in body and "2 jobs in total" in body


def test_hiring_manager_dashboard_hides_staff_cards(member_factory, client_for):
    hm = member_factory(role=Role.HIRING_MANAGER)
    body = client_for(hm.user).get(reverse("web:dashboard")).content.decode()
    assert "Documents processing" not in body


def test_job_edit_changes_status(member_factory, client_for, org):
    from apps.jobs.services import create_job

    rec = member_factory()
    job = create_job(org=org, user=rec.user, title="Role", description="Python", status="draft")
    c = client_for(rec.user)
    resp = c.post(
        reverse("web:job_edit", args=[job.pk]),
        {"title": "Role 2", "description": "Python", "status": "closed"},
    )
    assert resp.status_code == 302
    job.refresh_from_db()
    assert (job.title, job.status) == ("Role 2", JobDescription.Status.CLOSED)


def test_match_weights_are_clamped(member_factory, org):
    from apps.jobs.services import create_job, save_requirement

    rec = member_factory()
    job = create_job(org=org, user=rec.user, title="Role", description="x")
    save_requirement(job, user=rec.user, data={"kind": "skill", "value": "Python"})
    run = match_services.start_run(
        job, user=rec.user, weights={"requirements": 99, "semantic": -3, "title": float("nan")}
    )
    w = run.params["weights"]
    assert w["requirements"] == 1.0 and w["semantic"] == 0.0
    assert 0 <= w["title"] <= 1


def test_dsar_export_requires_post(member_factory, client_for):
    aud = member_factory(role=Role.AUDITOR)
    import uuid

    resp = client_for(aud.user).get(reverse("web:dsar_export", args=[uuid.uuid4()]))
    assert resp.status_code == 405


def test_download_filename_header_is_safe(org, member_factory, client_for):
    rec = member_factory()
    r = doc_services.ingest_file(
        org=org,
        filename='cv"\r\nX: y.txt',
        data=b"Jane Doe\njane@example.com\n",
        legal_basis="consent",
    )
    c = client_for(rec.user)
    url = reverse("web:document_download", args=[r.document.pk])
    token = doc_services.download_token(r.document, rec.user)
    resp = c.get(f"{url}?t={token}")
    assert resp.status_code == 200
    assert "\n" not in resp["Content-Disposition"] and '"cv' not in resp["Content-Disposition"][22:]
    assert io.BytesIO(resp.content).read().startswith(b"Jane")


@pytest.mark.parametrize(
    "query",
    [
        "min_years=abc",
        "max_years=inf",
        "min_years=nan",
        "updated_after=not-a-date",
        "updated_after=2026-13-45",
        "min_years=-5",
    ],
)
def test_candidate_filters_tolerate_bad_values(member_factory, query):
    from urllib.parse import parse_qsl

    from apps.candidates.selectors import org_candidates

    rec = member_factory()
    assert org_candidates(rec.org, filters=dict(parse_qsl(query))).count() == 0


def test_search_page_tolerates_bad_numbers(member_factory, client_for):
    rec = member_factory()
    resp = client_for(rec.user).get("/candidates/?min_years=inf&max_years=1e999&page=-3")
    assert resp.status_code == 200


def test_setup_demo_is_idempotent(tmp_path):
    from django.core.management import call_command

    from apps.accounts.models import Membership, Organization
    from apps.candidates.models import Candidate

    for _ in range(2):
        call_command(
            "setup_demo", password="a-long-demo-password", candidates=3, sample_dir=str(tmp_path)
        )
    org = Organization.objects.get(name="Demo Recruiting")
    assert Membership.objects.filter(org=org).count() == 4
    assert Candidate.objects.for_org(org).count() == 3
    job = JobDescription.objects.for_org(org).get()
    assert job.status == "open" and JobRequirement.objects.for_org(org).filter(confirmed=True)
    assert len(list(tmp_path.iterdir())) == 11


# --- Items completed from docs/changes.txt (D4, D5, D7, D8, D9, D10) ------------------------------


def _candidate(org):
    from django.utils import timezone

    from apps.candidates.models import Candidate

    return Candidate.all_objects.create(
        org=org,
        full_name="Ada Example",
        legal_basis="consent",
        retention_until=timezone.now() + timezone.timedelta(days=10),
        last_activity_at=timezone.now(),
    )


def test_profile_edits_education_skills_and_certifications(member_factory, client_for, org):
    from apps.candidates.models import CandidateSkill, Certification, Education

    rec = member_factory()
    c, cand = client_for(rec.user), _candidate(org)

    def post(route, *args, **data):
        return c.post(reverse(f"web:{route}", args=[cand.pk, *args]), data)

    post("candidate_child_add", "education", degree="MSc", field="CS", institution="Uni")
    edu = Education.all_objects.get(candidate=cand)
    assert edu.degree_level == "master"
    post("candidate_child_edit", "education", edu.pk, degree="PhD", institution="Uni")
    edu.refresh_from_db()
    assert (edu.degree, edu.degree_level) == ("PhD", "doctorate")

    post("candidate_child_add", "skill", name="python", years="2.5")
    skill = CandidateSkill.all_objects.get(candidate=cand)
    assert skill.months == 30
    post("candidate_child_edit", "skill", skill.pk, name="python", years="4", last_used_year="2025")
    skill.refresh_from_db()
    assert (skill.months, skill.last_used_year) == (48, 2025)

    post("candidate_child_add", "certification", name="CKA")
    cert = Certification.all_objects.get(candidate=cand)
    post("candidate_child_edit", "certification", cert.pk, name="CKAD")
    cert.refresh_from_db()
    assert cert.name == "CKAD"
    body = c.get(reverse("web:candidate_detail", args=[cand.pk])).content.decode()
    assert "CKAD" in body and "PhD" in body and "4y" in body


def test_ai_evaluation_page_is_for_admins_and_auditors(member_factory, client_for):
    assert client_for(member_factory().user).get(reverse("web:ai_evaluation")).status_code == 403
    aud = member_factory(role=Role.AUDITOR)
    body = client_for(aud.user).get(reverse("web:ai_evaluation")).content.decode()
    assert "blinding check" in body and "Search quality" in body


def test_usage_page_shows_org_usage(member_factory, client_for, org):
    from apps.ai.models import LLMUsage

    LLMUsage.objects.create(org_id=org.pk, feature="parse", model="m", outcome="ok", tokens_in=7)
    admin = member_factory(role=Role.ADMIN)
    assert client_for(member_factory().user).get(reverse("web:usage")).status_code == 403
    body = client_for(admin.user).get(reverse("web:usage")).content.decode()
    assert "parse" in body and "Quota left today" in body


def test_saved_search_stores_structured_filters(member_factory, client_for):
    from apps.search.models import SavedSearch

    rec = member_factory()
    client_for(rec.user).post(
        reverse("web:save_search"),
        {"name": "Py", "querystring": "q=backend&skills_all=python&page=3&evil=1"},
    )
    s = SavedSearch.all_objects.get(user=rec.user)
    assert s.query_text == "backend"
    assert s.filters == {"skills_all": "python"}
    assert s.querystring == "q=backend&skills_all=python"


def test_rectification_request_lifecycle(member_factory, client_for, org):
    from apps.compliance.models import AuditEvent, DataSubjectRequest

    admin = member_factory(role=Role.ADMIN)
    c, cand = client_for(admin.user), _candidate(org)
    resp = c.post(reverse("web:dsar_rectify", args=[cand.pk]), {"reason": "Phone is outdated"})
    assert resp.status_code == 302
    req = DataSubjectRequest.objects.get(candidate_id=cand.pk)
    assert (req.kind, req.status, req.reason) == ("rectification", "open", "Phone is outdated")
    c.post(reverse("web:dsar_complete", args=[req.pk]))
    req.refresh_from_db()
    assert req.status == "completed" and req.completed_at
    assert AuditEvent.objects.filter(action="dsar.rectification_completed").exists()


def test_privacy_page_lists_upcoming_purges(member_factory, client_for, org):
    _candidate(org)
    aud = member_factory(role=Role.AUDITOR)
    body = client_for(aud.user).get(reverse("web:dsar")).content.decode()
    assert "Scheduled deletions" in body and "Candidate " in body


# --- Logic bugs found in the 2026-11-30 sweep (docs/changes.txt section G) ------------------------


def test_new_job_cannot_start_closed(member_factory, client_for):
    rec = member_factory()
    c = client_for(rec.user)
    body = c.get(reverse("web:job_create")).content.decode()
    assert 'value="closed"' not in body
    resp = c.post(
        reverse("web:job_create"), {"title": "Role", "description": "Python", "status": "closed"}
    )
    assert resp.status_code == 200  # form error, nothing created
    assert not JobDescription.all_objects.exists()


def test_closed_job_cannot_start_a_match_run(member_factory, org):
    from apps.jobs.services import create_job, save_requirement

    rec = member_factory()
    job = create_job(org=org, user=rec.user, title="Role", description="x", status="closed")
    save_requirement(job, user=rec.user, data={"kind": "skill", "value": "Python"})
    with pytest.raises(match_services.MatchError, match="closed"):
        match_services.start_run(job, user=rec.user)


def test_admin_adds_member_without_account(member_factory, client_for, org):
    from apps.accounts.models import Membership, User

    admin = member_factory(role=Role.ADMIN)
    resp = client_for(admin.user).post(
        reverse("web:members"),
        {"email": "New.Person@Example.com", "role": "recruiter"},
        follow=True,
    )
    assert "Temporary password" in resp.content.decode()
    user = User.objects.get(email="new.person@example.com")
    assert Membership.objects.filter(user=user, org=org, role="recruiter").exists()
    assert user.has_usable_password()


def test_admin_cannot_demote_or_remove_self(member_factory, client_for):
    from apps.accounts import services as account_services

    admin = member_factory(role=Role.ADMIN)
    with pytest.raises(account_services.MembershipError):
        account_services.change_role(membership=admin, actor=admin.user, role="recruiter")
    with pytest.raises(account_services.MembershipError):
        account_services.remove_member(membership=admin, actor=admin.user)


def test_removing_member_drops_job_access(member_factory, org):
    from apps.accounts import services as account_services
    from apps.jobs.models import JobAccess
    from apps.jobs.services import create_job

    admin, hm = member_factory(role=Role.ADMIN), member_factory(role=Role.HIRING_MANAGER)
    job = create_job(org=org, user=admin.user, title="Role", description="x")
    JobAccess.all_objects.create(org=org, job=job, user=hm.user)
    account_services.remove_member(membership=hm, actor=admin.user)
    assert not JobAccess.all_objects.filter(user=hm.user).exists()


def test_retention_change_recomputes_dates_with_notice_floor(org):
    from django.utils import timezone

    from apps.candidates.models import Candidate
    from apps.candidates.services import RETENTION_MIN_NOTICE_DAYS, apply_retention_policy

    now = timezone.now()
    old = _candidate(org)
    Candidate.all_objects.filter(pk=old.pk).update(last_activity_at=now - timezone.timedelta(400))
    fresh = _candidate(org)
    apply_retention_policy(org, 365)
    old.refresh_from_db()
    fresh.refresh_from_db()
    assert old.retention_until >= now + timezone.timedelta(days=RETENTION_MIN_NOTICE_DAYS - 1)
    assert fresh.retention_until > now + timezone.timedelta(days=360)


def test_experience_dates_are_validated(member_factory, client_for, org):
    from apps.candidates.models import Experience

    rec = member_factory()
    cand = _candidate(org)
    url = reverse("web:candidate_child_add", args=[cand.pk, "experience"])
    client_for(rec.user).post(url, {"title": "Future", "start_year": "2999"})
    assert not Experience.all_objects.filter(title="Future").exists()
    client_for(rec.user).post(
        url, {"title": "Now", "start_year": "2020", "end_year": "2021", "is_current": "on"}
    )
    e = Experience.all_objects.get(title="Now")
    assert e.is_current and e.end_year is None


def test_experience_requirement_needs_years(member_factory, client_for, org):
    from apps.jobs.services import create_job

    rec = member_factory()
    job = create_job(org=org, user=rec.user, title="Role", description="x")
    client_for(rec.user).post(
        reverse("web:requirement_add", args=[job.pk]),
        {"kind": "experience", "value": "Backend", "importance": "must"},
    )
    assert not JobRequirement.all_objects.filter(job=job).exists()


def test_search_swaps_inverted_year_range(member_factory, client_for):
    rec = member_factory()
    body = client_for(rec.user).get("/candidates/?min_years=10&max_years=2").content.decode()
    assert "Minimum years was larger than maximum years" in body
