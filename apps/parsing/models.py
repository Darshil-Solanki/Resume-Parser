from django.db import models

from apps.core.models import TenantModel


class ParseResult(TenantModel):
    """Immutable record of one parser run over one document."""

    class Parser(models.TextChoices):
        RULES = "rules"
        LLM = "llm"
        MERGED = "merged"

    document = models.ForeignKey(
        "documents.Document", on_delete=models.CASCADE, related_name="parse_results"
    )
    parser = models.CharField(max_length=10, choices=Parser.choices)
    parser_version = models.CharField(max_length=20)
    prompt_version = models.CharField(max_length=20, blank=True)
    llm_model = models.CharField(max_length=80, blank=True)
    payload = models.JSONField()  # raw extraction (rules/llm) or normalized profile (merged)
    is_current = models.BooleanField(default=True)

    class Meta(TenantModel.Meta):
        indexes = [models.Index(fields=["document", "parser", "is_current"])]
