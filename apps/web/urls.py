from django.urls import path

from apps.web import candidate_views as cands
from apps.web import (
    compliance_views,
    gmail_views,
    insights_views,
    pipeline_views,
    search_views,
    settings_views,
    views,
)
from apps.web import document_views as docs
from apps.web import job_views as jobs

app_name = "web"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("onboarding/", views.onboarding, name="onboarding"),
    path("me/", views.my_account, name="my_account"),
    path("me/blind-mode/", views.blind_mode, name="blind_mode"),
    path("settings/members/", views.members, name="members"),
    path("settings/members/<uuid:membership_id>/role/", views.member_role, name="member_role"),
    path(
        "settings/members/<uuid:membership_id>/remove/", views.member_remove, name="member_remove"
    ),
    path("audit/", views.audit_log, name="audit_log"),
    path("documents/", docs.document_list, name="documents"),
    path("documents/upload/", docs.upload, name="upload"),
    path("documents/<uuid:document_id>/", docs.document_detail, name="document_detail"),
    path(
        "documents/<uuid:document_id>/download/", docs.document_download, name="document_download"
    ),
    path(
        "documents/<uuid:document_id>/reprocess/",
        docs.document_reprocess,
        name="document_reprocess",
    ),
    path("documents/<uuid:document_id>/delete/", docs.document_delete, name="document_delete"),
    path("candidates/", search_views.search, name="search"),
    path("candidates/saved/", search_views.save_search, name="save_search"),
    path(
        "candidates/saved/<uuid:search_id>/delete/",
        search_views.delete_saved_search,
        name="delete_saved_search",
    ),
    path("candidates/review/", cands.review_queue, name="review_queue"),
    path("candidates/<uuid:candidate_id>/", cands.candidate_detail, name="candidate_detail"),
    path("candidates/<uuid:candidate_id>/merge/", cands.candidate_merge, name="candidate_merge"),
    path(
        "candidates/<uuid:candidate_id>/fields/",
        cands.candidate_edit_fields,
        name="candidate_edit_fields",
    ),
    path(
        "candidates/<uuid:candidate_id>/reviewed/",
        cands.candidate_mark_reviewed,
        name="candidate_mark_reviewed",
    ),
    path(
        "candidates/<uuid:candidate_id>/<str:kind>/add/",
        cands.candidate_child_save,
        name="candidate_child_add",
    ),
    path(
        "candidates/<uuid:candidate_id>/<str:kind>/<uuid:record_id>/",
        cands.candidate_child_save,
        name="candidate_child_edit",
    ),
    path(
        "candidates/<uuid:candidate_id>/<str:kind>/<uuid:record_id>/delete/",
        cands.candidate_child_delete,
        name="candidate_child_delete",
    ),
    path("merges/<uuid:suggestion_id>/", cands.merge_resolve, name="merge_resolve"),
    path("pipeline/add/", pipeline_views.pipeline_add, name="pipeline_add"),
    path("pipeline/<uuid:entry_id>/", pipeline_views.pipeline_entry, name="pipeline_entry"),
    path("pipeline/<uuid:entry_id>/move/", pipeline_views.pipeline_move, name="pipeline_move"),
    path(
        "pipeline/<uuid:entry_id>/remove/", pipeline_views.pipeline_remove, name="pipeline_remove"
    ),
    path("jobs/", jobs.job_list, name="jobs"),
    path("jobs/new/", jobs.job_create, name="job_create"),
    path("jobs/<uuid:job_id>/", jobs.job_detail, name="job_detail"),
    path("jobs/<uuid:job_id>/edit/", jobs.job_edit, name="job_edit"),
    path("jobs/<uuid:job_id>/suggest/", jobs.job_suggest, name="job_suggest"),
    path("jobs/<uuid:job_id>/requirements/add/", jobs.requirement_save, name="requirement_add"),
    path(
        "jobs/<uuid:job_id>/requirements/confirm/",
        jobs.requirements_confirm,
        name="requirements_confirm",
    ),
    path(
        "jobs/<uuid:job_id>/requirements/<uuid:requirement_id>/",
        jobs.requirement_save,
        name="requirement_edit",
    ),
    path(
        "jobs/<uuid:job_id>/requirements/<uuid:requirement_id>/delete/",
        jobs.requirement_delete,
        name="requirement_delete",
    ),
    path("jobs/<uuid:job_id>/access/", jobs.job_access, name="job_access"),
    path("jobs/<uuid:job_id>/runs/", jobs.run_create, name="run_create"),
    path("runs/<uuid:run_id>/", jobs.run_detail, name="run_detail"),
    path("runs/<uuid:run_id>/resume/", jobs.run_resume, name="run_resume"),
    path("results/<uuid:result_id>/", jobs.result_detail, name="result_detail"),
    path("results/<uuid:result_id>/feedback/", jobs.result_feedback, name="result_feedback"),
    path("settings/", settings_views.org_settings, name="org_settings"),
    path("settings/mailboxes/", settings_views.mailboxes, name="mailboxes"),
    path(
        "settings/mailboxes/<uuid:mailbox_id>/rotate/",
        settings_views.mailbox_rotate,
        name="mailbox_rotate",
    ),
    path("settings/inbound/", settings_views.quarantine, name="quarantine"),
    path("settings/usage/", insights_views.usage, name="usage"),
    path("ai-evaluation/", insights_views.ai_evaluation, name="ai_evaluation"),
    path("compliance/dsar/", compliance_views.dsar, name="dsar"),
    path(
        "compliance/dsar/<uuid:candidate_id>/export/",
        compliance_views.dsar_export,
        name="dsar_export",
    ),
    path(
        "compliance/dsar/<uuid:candidate_id>/erase/", compliance_views.dsar_erase, name="dsar_erase"
    ),
    path(
        "compliance/dsar/<uuid:candidate_id>/rectify/",
        compliance_views.dsar_rectify,
        name="dsar_rectify",
    ),
    path(
        "compliance/requests/<uuid:request_id>/complete/",
        compliance_views.dsar_complete,
        name="dsar_complete",
    ),
    path("audit/verify/", compliance_views.audit_verify, name="audit_verify"),
    path("integrations/gmail/", gmail_views.gmail_home, name="gmail"),
    path("integrations/gmail/connect/", gmail_views.gmail_connect, name="gmail_connect"),
    path("integrations/gmail/callback/", gmail_views.gmail_callback, name="gmail_callback"),
    path(
        "integrations/gmail/<uuid:connection_id>/label/",
        gmail_views.gmail_label,
        name="gmail_label",
    ),
    path(
        "integrations/gmail/<uuid:connection_id>/disconnect/",
        gmail_views.gmail_disconnect,
        name="gmail_disconnect",
    ),
]
