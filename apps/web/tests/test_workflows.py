"""User-flow tests: identity conflicts, merging, the review queue, saved searches, the hiring
pipeline and what each role sees (docs/changes.txt section I)."""

import io
import json
import zipfile

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from apps.accounts.models import Role
from apps.candidates import services
from apps.candidates.models import Candidate, MergeSuggestion
from apps.documents import services as doc_services
from apps.documents.models import Document
from apps.jobs.models import JobAccess, JobDescription
from apps.matching import pipeline
from apps.matching.models import MatchResult, MatchRun, PipelineEntry
from tests.fixtures import files

pytestmark = pytest.mark.django_db


@pytest.fixture
def recruiter(member_factory):
    return member_factory(role=Role.RECRUITER)


@pytest.fixture
def ingest(recruiter, django_capture_on_commit_callbacks):
    def run(data=None, name="cv.pdf"):
        with django_capture_on_commit_callbacks(execute=True):
            r = doc_services.ingest_file(
                org=recruiter.org,
                filename=name,
                data=data or files.make_pdf(),
                legal_basis="consent",
                uploaded_by=recruiter.user,
            )
        return Document.all_objects.get(pk=r.document.pk)

    return run


def _cand(org, name="Pat Doe", **kw):
    now = timezone.now()
    return Candidate.all_objects.create(
        org=org,
        full_name=name,
        legal_basis="consent",
        retention_until=now,
        last_activity_at=now,
        **kw,
    )


def _result(org, job, cand, rank=1):
    run = MatchRun.all_objects.create(org=org, job=job, ranking_version="t", status="done")
    return MatchResult.all_objects.create(
        org=org, run=run, candidate=cand, alias=f"C-{rank:03}", rank=rank, baseline_score=0.5
    )


def _job(org, user, status="open"):
    return JobDescription.all_objects.create(
        org=org, title="Backend Engineer", description="d", status=status, created_by=user
    )


# --- identity: same email, different name ----------------------------------------------------


class TestIdentityConflict:
    def test_different_name_same_email_creates_separate_profile(self, ingest):
        first = ingest()
        other = files.RESUME_TEXT.replace("Jordan Rivera", "Alex Kim")
        second = ingest(files.make_docx(other), name="alex.docx")
        assert first.candidate_id != second.candidate_id
        jordan = Candidate.all_objects.get(pk=first.candidate_id)
        alex = Candidate.all_objects.get(pk=second.candidate_id)
        assert jordan.full_name == "Jordan Rivera"  # never silently renamed
        assert alex.full_name == "Alex Kim"
        s = MergeSuggestion.all_objects.get()
        assert {s.candidate_a_id, s.candidate_b_id} == {jordan.pk, alex.pk}
        assert "different name" in s.reason
        assert "possible_duplicate" in jordan.review_reasons and jordan.needs_review
        assert "possible_duplicate" in alex.review_reasons

    def test_same_name_still_links(self, ingest):
        first = ingest()
        second = ingest(files.make_docx(files.RESUME_TEXT + "\nAlso: GraphQL"), name="v2.docx")
        assert first.candidate_id == second.candidate_id
        assert not MergeSuggestion.all_objects.exists()

    def test_dismissing_the_pair_clears_the_duplicate_flag(self, ingest, recruiter):
        ingest()
        ingest(files.make_docx(files.RESUME_TEXT.replace("Jordan Rivera", "Alex Kim")), "a.docx")
        s = MergeSuggestion.all_objects.get()
        services.resolve_merge(s, merge=False, user=recruiter.user)
        for c in Candidate.all_objects.all():
            assert "possible_duplicate" not in c.review_reasons


# --- merging -----------------------------------------------------------------------------------


class TestMerge:
    def test_choose_which_profile_to_keep_and_move_job_history(self, recruiter, org):
        a, b = _cand(org, "Mia Laurent"), _cand(org, "Mia L.")
        job = _job(org, recruiter.user)
        res = _result(org, job, b)
        entry, _ = pipeline.add_to_pipeline(job, b, user=recruiter.user, result=res)
        lo, hi = sorted([a, b], key=lambda x: str(x.pk))
        s = MergeSuggestion.all_objects.create(
            org=org, candidate_a=lo, candidate_b=hi, reason="t", score=90
        )
        kept = services.resolve_merge(s, merge=True, user=recruiter.user, keep=a)
        assert kept.pk == a.pk and not Candidate.all_objects.filter(pk=b.pk).exists()
        res.refresh_from_db()
        entry.refresh_from_db()
        assert res.candidate_id == a.pk and entry.candidate_id == a.pk

    def test_keep_must_be_one_of_the_pair(self, recruiter, org):
        a, b, c = _cand(org), _cand(org), _cand(org)
        lo, hi = sorted([a, b], key=lambda x: str(x.pk))
        s = MergeSuggestion.all_objects.create(
            org=org, candidate_a=lo, candidate_b=hi, reason="t", score=90
        )
        with pytest.raises(services.MergeError):
            services.resolve_merge(s, merge=True, user=recruiter.user, keep=c)

    def test_manual_merge_page(self, recruiter, client_for, org):
        a = _cand(org, "Mia Laurent")
        b = _cand(org, "Alex Kim")
        cl = client_for(recruiter.user)
        url = reverse("web:candidate_merge", args=[a.pk])
        assert "Alex Kim" in cl.get(url, {"q": "alex"}).content.decode()
        assert "Keep Alex Kim" in cl.get(url, {"with": b.pk}).content.decode()
        resp = cl.post(url, {"other": b.pk, "keep": b.pk})
        assert resp.status_code == 302 and str(b.pk) in resp["Location"]
        assert not Candidate.all_objects.filter(pk=a.pk).exists()

    def test_manual_merge_rejects_foreign_profile(self, recruiter, client_for, org, other_org):
        a, foreign = _cand(org), _cand(other_org)
        url = reverse("web:candidate_merge", args=[a.pk])
        resp = client_for(recruiter.user).post(url, {"other": foreign.pk, "keep": a.pk})
        assert resp.status_code == 404
        assert Candidate.all_objects.filter(pk=foreign.pk).exists()

    def test_pair_shows_on_profile(self, recruiter, client_for, org):
        a, b = _cand(org, "Mia Laurent"), _cand(org, "Alex Kim")
        lo, hi = sorted([a, b], key=lambda x: str(x.pk))
        MergeSuggestion.all_objects.create(
            org=org, candidate_a=lo, candidate_b=hi, reason="same email, different name", score=1
        )
        body = client_for(recruiter.user).get(reverse("web:candidate_detail", args=[a.pk]))
        text = body.content.decode()
        assert "Possible duplicate" in text and "Not the same person" in text


# --- review queue ------------------------------------------------------------------------------


def test_mark_reviewed_next_says_where_you_are(recruiter, client_for, org):
    a = _cand(org, "First", needs_review=True, review_reasons=["low_confidence"])
    b = _cand(org, "Second", needs_review=True, review_reasons=["hidden_text"])
    b.parse_confidence = 0.9
    b.save()
    cl = client_for(recruiter.user)
    resp = cl.post(reverse("web:candidate_mark_reviewed", args=[a.pk]), {"next": "queue"})
    assert resp["Location"].endswith(f"{b.pk}/?queue=1")
    page = cl.get(resp["Location"]).content.decode()
    assert "First marked as reviewed" in page and "next profile in the queue: Second" in page
    assert "hidden (invisible) text" in page  # plain-language reason, not the code
    resp = cl.post(reverse("web:candidate_mark_reviewed", args=[b.pk]), {"next": "queue"})
    assert resp["Location"] == reverse("web:review_queue")


# --- saved search ------------------------------------------------------------------------------


def test_filter_updates_refresh_warnings_and_save_form(recruiter, client_for):
    cl = client_for(recruiter.user)
    resp = cl.get(
        reverse("web:search"),
        {"q": "", "min_years": "10", "max_years": "2"},
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="search-results",
    )
    body = resp.content.decode()
    assert "Minimum years was larger than maximum years" in body
    assert 'id="saved-querystring"' in body and "hx-swap-oob" in body
    assert "min_years=10" in body


# --- hiring pipeline ---------------------------------------------------------------------------


class TestPipeline:
    @pytest.fixture
    def setup(self, recruiter, member_factory, org):
        hm = member_factory(role=Role.HIRING_MANAGER)
        job = _job(org, recruiter.user)
        JobAccess.all_objects.create(org=org, job=job, user=hm.user)
        cand = _cand(org, "Jordan Rivera")
        return hm, job, cand, _result(org, job, cand)

    def test_hiring_manager_shortlists_from_ranking_and_decides(self, setup, client_for):
        hm, job, cand, res = setup
        cl = client_for(hm.user)
        resp = cl.post(reverse("web:pipeline_add"), {"result": res.pk})
        entry = PipelineEntry.all_objects.get(job=job, candidate=cand)
        assert resp["Location"] == reverse("web:pipeline_entry", args=[entry.pk])
        page = cl.get(resp["Location"]).content.decode()
        assert "Jordan Rivera" in page  # revealed once shortlisted
        assert "Full profile" not in page  # no access to the staff-only profile page
        cl.post(reverse("web:pipeline_move", args=[entry.pk]), {"stage": "interview"})
        entry.refresh_from_db()
        assert entry.stage == "interview"
        cl.post(reverse("web:pipeline_move", args=[entry.pk]), {"stage": "rejected"})
        entry.refresh_from_db()
        assert entry.stage == "interview"  # rejection needs a reason
        cl.post(
            reverse("web:pipeline_move", args=[entry.pk]),
            {"stage": "rejected", "note": "Not enough Kubernetes"},
        )
        entry.refresh_from_db()
        assert entry.stage == "rejected" and entry.events.count() == 3
        assert cl.post(reverse("web:pipeline_remove", args=[entry.pk])).status_code == 403

    def test_unassigned_hiring_manager_gets_404(self, setup, member_factory, client_for):
        _, job, cand, res = setup
        other_hm = member_factory(role=Role.HIRING_MANAGER)
        cl = client_for(other_hm.user)
        assert cl.post(reverse("web:pipeline_add"), {"result": res.pk}).status_code == 404
        entry, _ = pipeline.add_to_pipeline(job, cand, user=job.created_by)
        assert cl.get(reverse("web:pipeline_entry", args=[entry.pk])).status_code == 404

    def test_hiring_manager_cannot_shortlist_arbitrary_candidates(self, setup, client_for, org):
        hm, job, _, _ = setup
        stranger = _cand(org, "Not ranked")
        resp = client_for(hm.user).post(
            reverse("web:pipeline_add"), {"job": job.pk, "candidate": stranger.pk}
        )
        assert resp.status_code == 404
        assert not PipelineEntry.all_objects.filter(candidate=stranger).exists()

    def test_auditor_has_no_pipeline_access(self, setup, member_factory, client_for):
        _, _, _, res = setup
        auditor = member_factory(role=Role.AUDITOR)
        resp = client_for(auditor.user).post(reverse("web:pipeline_add"), {"result": res.pk})
        assert resp.status_code == 403

    def test_closed_job_cannot_take_new_candidates(self, recruiter, org):
        job = _job(org, recruiter.user, status="closed")
        with pytest.raises(pipeline.PipelineError):
            pipeline.add_to_pipeline(job, _cand(org), user=recruiter.user)

    def test_recruiter_shortlists_from_profile_and_sees_it_on_job(self, recruiter, client_for, org):
        job = _job(org, recruiter.user)
        cand = _cand(org, "Priya Sharma")
        cl = client_for(recruiter.user)
        cl.post(reverse("web:pipeline_add"), {"job": job.pk, "candidate": cand.pk})
        body = cl.get(reverse("web:job_detail", args=[job.pk])).content.decode()
        assert "Hiring pipeline" in body and "Priya Sharma" in body
        dash = cl.get(reverse("web:dashboard")).content.decode()
        assert "Open jobs: hiring pipeline" in dash

    def test_export_includes_hiring_decisions(self, setup, recruiter):
        from apps.compliance.privacy import export_candidate

        _, job, cand, _ = setup
        entry, _ = pipeline.add_to_pipeline(job, cand, user=recruiter.user)
        pipeline.move_stage(entry, stage="interview", user=recruiter.user, note="Round 1")
        data = export_candidate(cand, actor=recruiter.user)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            decisions = json.loads(zf.read("hiring_decisions.json"))
        assert decisions[0]["stage"] == "interview"
        assert any(h["note"] == "Round 1" for h in decisions[0]["history"])


# --- navigation and dashboards per role ----------------------------------------------------------


def test_account_menu_holds_security_and_sign_out_once(recruiter, client_for):
    body = client_for(recruiter.user).get(reverse("web:dashboard")).content.decode()
    assert body.count(">Sign out<") == 1
    assert body.count("Security (two-factor)") == 1
    assert "avatar-button" in body


def test_hiring_manager_dashboard_lists_their_jobs(member_factory, client_for, org):
    hm = member_factory(role=Role.HIRING_MANAGER)
    rec = member_factory(role=Role.RECRUITER)
    job = _job(org, rec.user)
    JobAccess.all_objects.create(org=org, job=job, user=hm.user)
    body = client_for(hm.user).get(reverse("web:dashboard")).content.decode()
    assert "Your jobs" in body and "Backend Engineer" in body
    assert "Upload resumes" not in body


def test_owner_sees_getting_started(member_factory, client_for):
    owner = member_factory(role=Role.OWNER)
    body = client_for(owner.user).get(reverse("web:dashboard")).content.decode()
    assert "Getting started" in body and "Invite your team" in body


def test_auditor_dashboard_shows_oversight_links(member_factory, client_for):
    auditor = member_factory(role=Role.AUDITOR)
    body = client_for(auditor.user).get(reverse("web:dashboard")).content.decode()
    assert "Oversight" in body and "Audit log" in body and "Your jobs" not in body


# --- found by the black-box test run (docs/changes.txt section I) ------------------------------


class _DownCache:
    """Stands in for Redis being unreachable."""

    def __getattr__(self, name):  # type: ignore[no-untyped-def]
        def fail(*a, **k):  # type: ignore[no-untyped-def]
            from redis.exceptions import ConnectionError as RedisConnectionError

            raise RedisConnectionError("down")

        return fail


def test_search_works_when_cache_is_down(recruiter, client_for, monkeypatch):
    from apps.search import embeddings

    monkeypatch.setattr(embeddings, "cache", _DownCache())
    resp = client_for(recruiter.user).get(
        reverse("web:search"), {"q": "' OR 1=1 --", "interpret": "1", "mode": "semantic"}
    )
    assert resp.status_code == 200


def test_llm_not_called_when_quota_store_is_down(monkeypatch):
    from apps.ai import clients

    monkeypatch.setattr(clients, "cache", _DownCache())
    with pytest.raises(clients.LLMUnavailableError):
        clients._acquire(None)


def test_inbound_webhook_asks_for_retry_when_cache_is_down(monkeypatch):
    from apps.integrations import inbound

    monkeypatch.setattr(inbound, "cache", _DownCache())
    with pytest.raises(inbound.NonceStoreUnavailable):
        inbound.claim_nonce("<id@example.com>")


def test_merge_keep_must_be_one_of_the_pair_in_the_view(recruiter, client_for, org, other_org):
    a, b = _cand(org, "A One"), _cand(org, "B Two")
    lo, hi = sorted([a, b], key=lambda x: str(x.pk))
    s = MergeSuggestion.all_objects.create(
        org=org, candidate_a=lo, candidate_b=hi, reason="t", score=1
    )
    third = _cand(other_org, "Elsewhere")
    resp = client_for(recruiter.user).post(
        reverse("web:merge_resolve", args=[s.pk]), {"action": "merge", "keep": third.pk}
    )
    assert resp.status_code == 404
    assert Candidate.all_objects.filter(pk__in=[a.pk, b.pk, third.pk]).count() == 3


class TestPipelineStagesOnlyMoveForward:
    @pytest.fixture
    def entry(self, recruiter, org):
        job = _job(org, recruiter.user)
        e, _ = pipeline.add_to_pipeline(job, _cand(org), user=recruiter.user)
        return e

    def test_cannot_move_back(self, entry, recruiter):
        pipeline.move_stage(entry, stage="offer", user=recruiter.user)  # skipping ahead is fine
        with pytest.raises(pipeline.PipelineError, match="cannot move back"):
            pipeline.move_stage(entry, stage="interview", user=recruiter.user)

    @pytest.mark.parametrize("final", ["hired", "rejected"])
    def test_final_stages_are_final(self, entry, recruiter, final):
        pipeline.move_stage(entry, stage=final, user=recruiter.user, note="decided")
        for stage in ["shortlisted", "interview", "offer", "hired", "rejected"]:
            if stage == final:
                continue
            with pytest.raises(pipeline.PipelineError):
                pipeline.move_stage(entry, stage=stage, user=recruiter.user, note="x")
        pipeline.add_comment(entry, user=recruiter.user, note="still allowed")
        entry.refresh_from_db()
        assert entry.stage == final

    def test_view_refuses_hired_to_offer_and_offers_only_forward_moves(
        self, entry, recruiter, client_for
    ):
        cl = client_for(recruiter.user)
        url = reverse("web:pipeline_entry", args=[entry.pk])
        cl.post(reverse("web:pipeline_move", args=[entry.pk]), {"stage": "interview"})
        page = cl.get(url).content.decode()
        assert 'value="offer"' in page and 'value="shortlisted"' not in page
        cl.post(reverse("web:pipeline_move", args=[entry.pk]), {"stage": "hired"})
        cl.post(reverse("web:pipeline_move", args=[entry.pk]), {"stage": "offer"})
        entry.refresh_from_db()
        assert entry.stage == "hired"
        page = cl.get(url).content.decode()
        assert "The decision is final" in page and 'name="stage"' not in page


def test_upload_spinner_is_hidden_until_a_request_runs():
    from django.conf import settings

    css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    assert ".htmx-indicator{display:none}" in css
    assert ".htmx-request .htmx-indicator" in css


def test_two_factor_qr_code_is_on_white_in_every_theme():
    import re

    from django.conf import settings

    css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    rule = re.search(r'\.auth-card img\[src\^="data:image/svg"\]\{([^}]*)\}', css)
    assert rule and "background-color:#fff" in rule.group(1) and "padding" in rule.group(1)


# --- round 4: sign-in, accounts, blind mode, ranking list, audit log --------------------------


def test_password_reset_for_unknown_address_sends_nothing(client, mailoutbox):
    resp = client.post(reverse("account_reset_password"), {"email": "nobody@example.com"})
    assert resp.status_code == 302  # same "check your inbox" page as for a real account
    assert mailoutbox == []


def test_reset_link_opened_while_signed_in_as_someone_else_has_no_signed_out_notice(
    member_factory, client_for
):
    new_password = get_random_string(20)
    from allauth.account.forms import default_token_generator
    from allauth.account.utils import user_pk_to_url_str

    other = member_factory().user
    c = client_for(member_factory().user)
    url = reverse(
        "account_reset_password_from_key",
        kwargs={
            "uidb36": user_pk_to_url_str(other),
            "key": default_token_generator.make_token(other),
        },
    )
    resp = c.get(url, follow=True)
    resp = c.post(
        resp.redirect_chain[-1][0] if resp.redirect_chain else url,
        {"password1": new_password, "password2": new_password},
        follow=True,
    )
    body = resp.content.decode()
    assert "signed out" not in body.lower()
    other.refresh_from_db()
    assert other.check_password(new_password)


def test_too_many_failed_sign_ins_says_how_long_to_wait(member_factory, client, settings):
    settings.ACCOUNT_RATE_LIMITS = {"login_failed": "10/m/ip,5/5m/key"}
    m = member_factory(mfa=False)
    for _ in range(5):
        client.post(reverse("account_login"), {"login": m.user.email, "password": "nope"})
    body = client.post(
        reverse("account_login"), {"login": m.user.email, "password": "nope"}
    ).content.decode()
    assert "Too many failed sign-in attempts" in body
    assert "wait 5 minutes" in body or "wait 4 minutes" in body


def test_lockout_page_says_how_long_to_wait(rf):
    from datetime import timedelta

    from django.template.loader import render_to_string

    html = render_to_string(
        "account/lockout.html",
        {"failure_limit": 10, "cooloff_timedelta": timedelta(hours=1)},
        request=rf.get("/"),
    )
    assert "wait 1 hour" in html


class TestBlindModeIsAnAccountSetting:
    def test_sticks_across_pages_until_turned_off(self, recruiter, client_for, org):
        c = _cand(org, name="Visible Person", needs_review=True)
        cl = client_for(recruiter.user)
        assert "Visible Person" in cl.get(reverse("web:review_queue")).content.decode()
        resp = cl.post(reverse("web:blind_mode"), {"on": "1", "next": "https://evil.example/"})
        assert resp["Location"] == reverse("web:my_account")  # no open redirect
        for url in (
            reverse("web:review_queue"),
            reverse("web:candidate_detail", args=[c.pk]),
            reverse("web:search") + "?q=Visible",
        ):
            assert "Visible Person" not in cl.get(url).content.decode(), url
        assert "blind mode" in cl.get(reverse("web:my_account")).content.decode()
        cl.post(reverse("web:blind_mode"), {"on": "0"})
        assert "Visible Person" in cl.get(reverse("web:review_queue")).content.decode()

    def test_my_account_page_shows_org_role_and_toggle(self, recruiter, client_for):
        body = client_for(recruiter.user).get(reverse("web:my_account")).content.decode()
        assert recruiter.org.name in body and "Recruiter" in body
        assert "Blind review mode" in body and "Turn on" in body


def test_ranking_lists_the_shortlist_size_with_the_rest_one_click_away(recruiter, client_for, org):
    job = _job(org, recruiter.user)
    run = MatchRun.all_objects.create(
        org=org, job=job, ranking_version="t", status="done", params={"shortlist_size": 2}
    )
    for i in range(5):
        MatchResult.all_objects.create(
            org=org,
            run=run,
            candidate=_cand(org, name=f"Person {i}"),
            alias=f"C-{i:03}",
            rank=i + 1,
            baseline_score=0.5,
        )
    c = client_for(recruiter.user)
    body = c.get(reverse("web:run_detail", args=[run.pk])).content.decode()
    assert "Person 1" in body and "Person 2" not in body
    assert "Showing the top 2 of 5 retrieved candidates" in body and "Show all 5<" in body
    body = c.get(reverse("web:run_detail", args=[run.pk]) + "?all=1").content.decode()
    assert "Person 4" in body and "Showing all 5 retrieved candidates" in body
    assert "Show the top 2 only" in body and "first 100" not in body


def test_show_all_really_lists_every_retrieved_candidate(recruiter, client_for, org):
    job = _job(org, recruiter.user)
    run = MatchRun.all_objects.create(
        org=org, job=job, ranking_version="t", status="done", params={"shortlist_size": 5}
    )
    for i in range(120):
        MatchResult.all_objects.create(
            org=org,
            run=run,
            candidate=_cand(org, name=f"P{i:03}x"),
            alias=f"C-{i:03}",
            rank=i + 1,
            baseline_score=0.5,
        )
    body = (
        client_for(recruiter.user)
        .get(reverse("web:run_detail", args=[run.pk]) + "?all=1")
        .content.decode()
    )
    assert "P119x" in body and "Showing all 120" in body


def test_change_password_goes_to_plain_sign_in_not_back_to_the_form(member_factory, client):
    new_password = get_random_string(20)
    m = member_factory(mfa=False)
    client.post(
        reverse("account_login"), {"login": m.user.email, "password": "correct-horse-battery"}
    )
    resp = client.post(
        reverse("account_change_password"),
        {
            "oldpassword": "correct-horse-battery",
            "password1": new_password,
            "password2": new_password,
        },
    )
    assert resp["Location"] == reverse("account_login")  # no ?next= back to change password
    body = client.get(resp["Location"]).content.decode()
    assert "Password successfully changed" in body and "signed out" not in body.lower()
    resp = client.post(reverse("account_login"), {"login": m.user.email, "password": new_password})
    assert resp["Location"] == reverse("web:dashboard")


def test_hiring_team_is_explained_and_shown(recruiter, member_factory, client_for, org):
    hm = member_factory(role=Role.HIRING_MANAGER)
    job = _job(org, recruiter.user)
    c = client_for(recruiter.user)
    body = c.get(reverse("web:job_detail", args=[job.pk])).content.decode()
    assert "Hiring team" in body and "Assign to job" in body
    resp = c.post(reverse("web:job_access", args=[job.pk]), {"user_id": hm.user_id}, follow=True)
    assert "hiring team" in resp.content.decode()
    assert JobAccess.all_objects.filter(job=job, user=hm.user).exists()


def test_audit_log_reads_as_sentences_with_people_not_ids(
    recruiter, member_factory, client_for, org
):
    from apps.compliance.services import record_event

    cand = _cand(org, name="Alex Kim")
    job = _job(org, recruiter.user)
    entry, _ = pipeline.add_to_pipeline(job, cand, user=recruiter.user)
    pipeline.move_stage(entry, stage="interview", user=recruiter.user)
    record_event(org=org, actor=recruiter.user, action="candidate.viewed", target=cand)
    auditor = member_factory(role=Role.AUDITOR)
    body = client_for(auditor.user).get(reverse("web:audit_log")).content.decode()
    assert recruiter.user.email in body
    assert "Opened Alex Kim&#x27;s profile" in body
    assert "Moved Alex Kim from Shortlisted to Interviewing for “Backend Engineer”" in body
    for leak in ("candidates.candidate", "matching.pipelineentry", str(recruiter.user.pk)[:8]):
        assert leak not in body
    # Filter by plain-language category, not by internal action codes.
    body = client_for(auditor.user).get(reverse("web:audit_log") + "?category=pipeline")
    assert "Opened Alex Kim" not in body.content.decode()
