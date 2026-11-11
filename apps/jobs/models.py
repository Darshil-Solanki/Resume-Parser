from django.conf import settings
from django.db import models

from apps.core.models import TenantModel


class JobDescription(TenantModel):
    class Status(models.TextChoices):
        DRAFT = "draft"
        OPEN = "open"
        CLOSED = "closed"

    title = models.CharField(max_length=200)
    description = models.TextField()
    location = models.CharField(max_length=200, blank=True)
    remote_policy = models.CharField(
        max_length=20,
        blank=True,
        choices=[("onsite", "On-site"), ("hybrid", "Hybrid"), ("remote", "Remote")],
    )
    min_years = models.FloatField(null=True, blank=True)
    seniority = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta(TenantModel.Meta):
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.title


class JobRequirement(TenantModel):
    class Kind(models.TextChoices):
        SKILL = "skill"
        EXPERIENCE = "experience", "Years of experience"
        EDUCATION = "education", "Education level"
        CERTIFICATION = "certification"
        KEYWORD = "keyword"

    class Importance(models.TextChoices):
        MUST = "must", "Must have"
        NICE = "nice", "Nice to have"

    job = models.ForeignKey(JobDescription, on_delete=models.CASCADE, related_name="requirements")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    skill = models.ForeignKey(
        "taxonomy.Skill", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    value = models.CharField(max_length=200)
    importance = models.CharField(max_length=4, choices=Importance.choices, default=Importance.NICE)
    min_years = models.FloatField(null=True, blank=True)
    weight = models.FloatField(default=1.0)
    origin = models.CharField(
        max_length=20,
        choices=[
            ("ai_suggested", "AI suggested"),
            ("rules_suggested", "Rules suggested"),
            ("human", "Human"),
        ],
        default="human",
    )
    confirmed = models.BooleanField(default=False)
    ordinal = models.PositiveSmallIntegerField(default=0)

    class Meta(TenantModel.Meta):
        ordering = ["ordinal", "created_at"]

    def __str__(self) -> str:
        return f"{self.get_importance_display()}: {self.value}"


class JobAccess(TenantModel):
    """Grants a hiring manager access to one job's match runs and feedback."""

    job = models.ForeignKey(JobDescription, on_delete=models.CASCADE, related_name="access")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="job_access"
    )

    class Meta(TenantModel.Meta):
        constraints = [models.UniqueConstraint(fields=["job", "user"], name="uniq_job_access")]
