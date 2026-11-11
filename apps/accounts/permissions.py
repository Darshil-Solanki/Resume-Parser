"""RBAC: a single map from action to the roles allowed to perform it.

Views and services ask ``can(membership, action)``; nothing else hard-codes role names.
Object-level scoping (e.g. hiring managers only see assigned jobs) lives in selectors.
"""

from enum import StrEnum

from apps.accounts.models import Membership, Role


class Action(StrEnum):
    CANDIDATE_VIEW = "candidate.view"
    CANDIDATE_EDIT = "candidate.edit"
    DOCUMENT_UPLOAD = "document.upload"
    DOCUMENT_DOWNLOAD = "document.download"
    JOB_MANAGE = "job.manage"
    JOB_VIEW_ASSIGNED = "job.view_assigned"
    MATCH_RUN = "match.run"
    MATCH_FEEDBACK = "match.feedback"
    PIPELINE_MANAGE = "pipeline.manage"
    MEMBERS_MANAGE = "members.manage"
    ORG_SETTINGS_MANAGE = "org.settings_manage"
    INTEGRATIONS_MANAGE = "integrations.manage"
    AUDIT_VIEW = "audit.view"
    DSAR_MANAGE = "dsar.manage"
    BIAS_REPORT_VIEW = "bias_report.view"


_ADMINS = {Role.OWNER, Role.ADMIN}
_STAFF = _ADMINS | {Role.RECRUITER}

PERMISSIONS: dict[Action, frozenset[str]] = {
    Action.CANDIDATE_VIEW: frozenset(_STAFF),
    Action.CANDIDATE_EDIT: frozenset(_STAFF),
    Action.DOCUMENT_UPLOAD: frozenset(_STAFF),
    Action.DOCUMENT_DOWNLOAD: frozenset(_STAFF),
    Action.JOB_MANAGE: frozenset(_STAFF),
    Action.JOB_VIEW_ASSIGNED: frozenset(_STAFF | {Role.HIRING_MANAGER}),
    Action.MATCH_RUN: frozenset(_STAFF),
    Action.MATCH_FEEDBACK: frozenset(_STAFF | {Role.HIRING_MANAGER}),
    # Shortlist candidates and move them through interview/offer/hire. Hiring managers only on
    # jobs they are assigned to (object scoping in the views).
    Action.PIPELINE_MANAGE: frozenset(_STAFF | {Role.HIRING_MANAGER}),
    Action.MEMBERS_MANAGE: frozenset(_ADMINS),
    Action.ORG_SETTINGS_MANAGE: frozenset(_ADMINS),
    Action.INTEGRATIONS_MANAGE: frozenset(_ADMINS),
    Action.AUDIT_VIEW: frozenset(_ADMINS | {Role.AUDITOR}),
    Action.DSAR_MANAGE: frozenset(_ADMINS | {Role.AUDITOR}),
    Action.BIAS_REPORT_VIEW: frozenset(_ADMINS | {Role.AUDITOR}),
}


def can(membership: Membership | None, action: Action) -> bool:
    if membership is None:
        return False
    return membership.role in PERMISSIONS[action]
