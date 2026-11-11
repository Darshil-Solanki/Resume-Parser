import re

import pytest
from allauth.mfa.models import Authenticator
from django.test import Client

from apps.accounts.models import Role
from apps.accounts.tests.factories import MembershipFactory, OrganizationFactory


@pytest.fixture
def org(db):
    return OrganizationFactory(name="Acme")


@pytest.fixture
def other_org(db):
    return OrganizationFactory(name="Globex")


def enrol_totp(user) -> None:
    """Mark a user as having TOTP so MFA-required roles can use the app in tests."""
    Authenticator.objects.create(user=user, type=Authenticator.Type.TOTP, data={"secret": "x"})


@pytest.fixture
def member_factory(org):
    def make(role: str = Role.RECRUITER, organization=None, mfa: bool = True):
        membership = MembershipFactory(org=organization or org, role=role)
        if mfa:
            enrol_totp(membership.user)
        return membership

    return make


@pytest.fixture
def client_for():
    def make(user) -> Client:
        c = Client()
        c.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        return c

    return make


def _echo_rules(prompt: str, schema):  # type: ignore[no-untyped-def]
    """Default fake LLM: answers extraction prompts with the rule parser's output."""
    from apps.parsing import rules

    if schema.__name__ == "ResumeExtraction":
        m = re.search(r"<resume>\n(.*)\n</resume>", prompt, re.S)
        body = m.group(1) if m else prompt
        out = rules.parse(body)
        # A real LLM copies redaction placeholders into contact fields (see extract_v1.txt).
        out.contact.emails += re.findall(r"\[EMAIL_\d+\]", body)
        out.contact.phones += re.findall(r"\[PHONE_\d+\]", body)
        return out.model_dump()
    if schema.__name__ == "CandidateAssessment":
        return _fake_assessment(prompt)
    if schema.__name__ == "RequirementSuggestions":
        from apps.jobs.services import _rules_suggest

        m = re.search(r"<job>\n(.*)\n</job>", prompt, re.S)
        return _rules_suggest(m.group(1) if m else prompt).model_dump()
    return None


def _fake_assessment(prompt: str) -> dict:
    """Deterministic stand-in for the AI ranker: a requirement is 'met' when its value
    appears on the card, quoting the card line as evidence."""
    card = re.search(r"<card>\n(.*)\n</card>", prompt, re.S).group(1)
    alias = re.search(r"Candidate (C-\d+)", card).group(1)
    verdicts, credit, total = [], 0.0, 0.0
    for rid, imp, value in re.findall(
        r"- id=(\S+) \[(MUST|NICE)\] \w+: (.+?)(?: \(min|$)", prompt, re.M
    ):
        w = 2.0 if imp == "MUST" else 1.0
        total += w
        line = next(
            (ln.strip(" -*") for ln in card.split("\n") if value.lower() in ln.lower()), None
        )
        if line:
            credit += w
        verdicts.append(
            {
                "requirement_id": rid,
                "verdict": "met" if line else "not_met",
                "rationale": "Listed on the card." if line else "Not on the card.",
                "evidence_quotes": [line] if line else [],
            }
        )
    score = round(100 * credit / total) if total else 0
    return {
        "alias": alias,
        "overall_score": score,
        "confidence": "medium",
        "requirements": verdicts,
        "strengths": ["Relevant skills listed"],
        "gaps": [],
        "summary": "Deterministic test assessment.",
    }


@pytest.fixture(autouse=True)
def fake_llm(db):
    """Fresh FakeProvider per test + taxonomy caches reset."""
    from apps.ai.clients import reset_fake_provider
    from apps.taxonomy.services import taxonomy_index

    taxonomy_index.cache_clear()
    provider = reset_fake_provider()
    provider.default = _echo_rules
    return provider
