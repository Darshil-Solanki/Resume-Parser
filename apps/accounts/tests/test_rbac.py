import pytest

from apps.accounts.models import Membership, Role
from apps.accounts.permissions import PERMISSIONS, Action, can

# The documented matrix (docs/readme.md). Changing PERMISSIONS without updating this fails CI.
EXPECTED = {
    Role.OWNER: set(Action),
    Role.ADMIN: set(Action),
    Role.RECRUITER: {
        Action.CANDIDATE_VIEW,
        Action.CANDIDATE_EDIT,
        Action.DOCUMENT_UPLOAD,
        Action.DOCUMENT_DOWNLOAD,
        Action.JOB_MANAGE,
        Action.JOB_VIEW_ASSIGNED,
        Action.MATCH_RUN,
        Action.MATCH_FEEDBACK,
        Action.PIPELINE_MANAGE,
    },
    Role.HIRING_MANAGER: {
        Action.JOB_VIEW_ASSIGNED,
        Action.MATCH_FEEDBACK,
        Action.PIPELINE_MANAGE,
    },
    Role.AUDITOR: {Action.AUDIT_VIEW, Action.DSAR_MANAGE, Action.BIAS_REPORT_VIEW},
}


def test_every_action_is_mapped():
    assert set(PERMISSIONS) == set(Action)


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("action", list(Action))
def test_matrix(role, action):
    m = Membership(role=role)
    assert can(m, action) is (action in EXPECTED[role])


def test_no_membership_cannot_do_anything():
    assert not any(can(None, a) for a in Action)
