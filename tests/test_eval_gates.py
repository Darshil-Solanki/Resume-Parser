"""AI-quality CI gates . Deterministic: rules parser on synthetic_v1, no network."""

import pytest

from apps.parsing.management.commands.eval_parsing import run_eval

pytestmark = pytest.mark.django_db


@pytest.fixture(scope="module")
def summary(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return run_eval("rules", n=60, seed=11)


def test_contact_extraction_gate(summary):
    assert summary["email_accuracy"] >= 0.98
    assert summary["phone_accuracy"] >= 0.98


def test_skills_gate(summary):
    assert summary["skills"]["f1"] >= 0.65


def test_experience_and_dates_gate(summary):
    assert summary["experiences"]["f1"] >= 0.80
    assert summary["date_accuracy"] >= 0.90


def test_rules_never_emit_unverified_items(summary):
    assert summary["unverified_rate"] == 0.0
