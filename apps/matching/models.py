from django.conf import settings
from django.db import models

from apps.core.models import TenantModel


class MatchRun(TenantModel):
    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        DONE = "done"
        FAILED = "failed"

    class Ranker(models.TextChoices):
        AI = "ai", "AI ranking"
        BASELINE_FALLBACK = "baseline_fallback", "Baseline (AI unavailable)"
        BASELINE = "baseline", "Baseline only (by request)"

    job = models.ForeignKey(
        "jobs.JobDescription", on_delete=models.CASCADE, related_name="match_runs"
    )
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    ranker = models.CharField(max_length=20, choices=Ranker.choices, default=Ranker.AI)
    params = models.JSONField(default=dict)  # weights, must_have_mode, shortlist size, filters
    requirements_snapshot = models.JSONField(default=list)
    job_snapshot = models.JSONField(default=dict)
    ranking_version = models.CharField(max_length=20)
    rank_prompt_version = models.CharField(max_length=20, blank=True)
    llm_model = models.CharField(max_length=80, blank=True)
    embed_model = models.CharField(max_length=80, blank=True)
    taxonomy_version = models.CharField(max_length=20, blank=True)
    candidate_count = models.PositiveIntegerField(default=0)
    ai_shortlist_size = models.PositiveIntegerField(default=0)
    ai_scored = models.PositiveIntegerField(default=0)
    tokens_in = models.PositiveIntegerField(default=0)
    tokens_out = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ["-created_at"]


class MatchResult(TenantModel):
    class AIStatus(models.TextChoices):
        DONE = "done"
        PENDING = "pending"
        FAILED = "failed"
        SKIPPED = "skipped"  # outside the AI shortlist

    run = models.ForeignKey(MatchRun, on_delete=models.CASCADE, related_name="results")
    candidate = models.ForeignKey(
        "candidates.Candidate", on_delete=models.CASCADE, related_name="+"
    )
    alias = models.CharField(max_length=10)
    rank = models.PositiveIntegerField(default=0)
    baseline_rank = models.PositiveIntegerField(default=0)
    baseline_score = models.FloatField()
    breakdown = models.JSONField(default=dict)
    baseline_explanation = models.JSONField(default=dict)
    ai_status = models.CharField(max_length=10, choices=AIStatus.choices, default=AIStatus.SKIPPED)
    ai_score = models.FloatField(null=True, blank=True)
    ai_confidence = models.CharField(max_length=10, blank=True)
    ai_output_raw = models.JSONField(null=True, blank=True)
    ai_output_validated = models.JSONField(null=True, blank=True)
    card = models.TextField(blank=True)  # exactly what the AI saw (blinded)
    flags = models.JSONField(default=list, blank=True)
    tokens_in = models.PositiveIntegerField(default=0)
    tokens_out = models.PositiveIntegerField(default=0)

    class Meta(TenantModel.Meta):
        ordering = ["rank"]
        indexes = [models.Index(fields=["run", "rank"])]
        constraints = [
            models.UniqueConstraint(fields=["run", "candidate"], name="uniq_result_run_candidate")
        ]

    @property
    def display_score(self) -> float:
        return self.ai_score if self.ai_score is not None else round(self.baseline_score * 100)


class MatchFeedback(TenantModel):
    class Label(models.TextChoices):
        RELEVANT = "relevant"
        NOT_RELEVANT = "not_relevant", "Not relevant"
        SHORTLISTED = "shortlisted"

    result = models.ForeignKey(MatchResult, on_delete=models.CASCADE, related_name="feedback")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    label = models.CharField(max_length=20, choices=Label.choices)
    note = models.CharField(max_length=500, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ["-created_at"]


class PipelineEntry(TenantModel):
    """A candidate being considered for a job, and how far they have got.

    Ranking results are blinded; a candidate enters the pipeline when a recruiter or hiring
    manager shortlists them, and from then on the people working on that job see the full
    profile so they can interview and decide.
    """

    class Stage(models.TextChoices):
        SHORTLISTED = "shortlisted", "Shortlisted"
        INTERVIEW = "interview", "Interviewing"
        OFFER = "offer", "Offer made"
        HIRED = "hired", "Hired"
        REJECTED = "rejected", "Rejected"

    job = models.ForeignKey(
        "jobs.JobDescription", on_delete=models.CASCADE, related_name="pipeline"
    )
    candidate = models.ForeignKey(
        "candidates.Candidate", on_delete=models.CASCADE, related_name="+"
    )
    stage = models.CharField(max_length=12, choices=Stage.choices, default=Stage.SHORTLISTED)
    result = models.ForeignKey(
        MatchResult, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta(TenantModel.Meta):
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(fields=["job", "candidate"], name="uniq_pipeline_job_candidate")
        ]


class PipelineEvent(TenantModel):
    """One stage change (or comment) on a pipeline entry, newest first."""

    entry = models.ForeignKey(PipelineEntry, on_delete=models.CASCADE, related_name="events")
    from_stage = models.CharField(max_length=12, blank=True)
    to_stage = models.CharField(max_length=12, blank=True)
    note = models.CharField(max_length=1000, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta(TenantModel.Meta):
        ordering = ["-created_at"]
