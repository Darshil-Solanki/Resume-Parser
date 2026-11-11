from django.db import models


class LLMResponseCache(models.Model):
    """Validated LLM outputs keyed by hash(feature, prompt version, model, input). Re-uploads
    and reprocessing of identical text never spend quota twice."""

    key = models.CharField(max_length=64, primary_key=True)
    feature = models.CharField(max_length=40)
    model = models.CharField(max_length=80)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class LLMUsage(models.Model):
    class Outcome(models.TextChoices):
        OK = "ok"
        CACHE_HIT = "cache_hit"
        RATE_LIMITED = "rate_limited"
        QUOTA_EXHAUSTED = "quota_exhausted"
        ERROR = "error"
        INVALID_OUTPUT = "invalid_output"

    org_id = models.UUIDField(null=True, blank=True, db_index=True)
    feature = models.CharField(max_length=40)
    model = models.CharField(max_length=80)
    tokens_in = models.PositiveIntegerField(default=0)
    tokens_out = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(default=0)
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
