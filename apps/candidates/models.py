from django.conf import settings
from django.contrib.postgres.search import SearchVectorField
from django.db import models

from apps.core.fields import ListField
from apps.core.models import TenantModel


class Source(models.TextChoices):
    PARSED = "parsed", "Parsed"
    EDITED = "edited", "Edited by a human"


class Candidate(TenantModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        ARCHIVED = "archived"
        PENDING_DELETION = "pending_deletion"

    full_name = models.CharField(max_length=200, blank=True)
    # Contact PII: AES-GCM ciphertext + HMAC blind index (ADR-0005)
    email_ciphertexts = ListField()
    email_hashes = ListField()
    phone_ciphertexts = ListField()
    phone_hashes = ListField()
    location_city = models.CharField(max_length=120, blank=True)
    location_country = models.CharField(max_length=120, blank=True, db_index=True)
    headline = models.CharField(max_length=300, blank=True)
    summary = models.TextField(blank=True)
    current_title = models.CharField(max_length=200, blank=True)
    total_experience_months = models.PositiveIntegerField(default=0, db_index=True)
    highest_degree_level = models.CharField(max_length=20, blank=True, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    needs_review = models.BooleanField(default=False, db_index=True)
    review_reasons = ListField()
    parse_confidence = models.FloatField(default=0)
    parser = models.CharField(max_length=10, blank=True)  # rules | merged
    profile_version = models.PositiveIntegerField(default=1)
    edited_fields = ListField()
    dismissed = ListField()
    legal_basis = models.CharField(max_length=30)
    legal_basis_evidence = models.CharField(max_length=300, blank=True)
    retention_until = models.DateTimeField(db_index=True)
    retention_warning_sent_at = models.DateTimeField(null=True, blank=True)
    last_activity_at = models.DateTimeField()
    # Postgres full-text vector. Postgres-only GIN/trigram indexes and the SQLite FTS5 table
    # are created by migration 0003 (apps/search/keyword.py reads both).
    search_vector = SearchVectorField(null=True, editable=False)
    links = ListField()
    languages = ListField()
    flags = ListField()

    class Meta(TenantModel.Meta):
        indexes = [
            models.Index(fields=["org", "status", "last_activity_at"]),
        ]

    def __str__(self) -> str:
        return self.full_name or f"Candidate {str(self.pk)[:8]}"

    @property
    def emails(self) -> list[str]:
        from apps.core.crypto import decrypt_field

        return [decrypt_field(c) for c in self.email_ciphertexts]

    @property
    def phones(self) -> list[str]:
        from apps.core.crypto import decrypt_field

        return [decrypt_field(c) for c in self.phone_ciphertexts]

    @property
    def years_experience(self) -> float:
        return round(self.total_experience_months / 12, 1)


class _ChildRecord(TenantModel):
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="+")
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.PARSED)
    confidence = models.FloatField(default=1.0)
    evidence = models.JSONField(default=list, blank=True)

    class Meta(TenantModel.Meta):
        abstract = True


class Experience(_ChildRecord):
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="experiences")
    title = models.CharField(max_length=200)
    normalized_title = models.CharField(max_length=200, blank=True)
    seniority = models.CharField(max_length=20, blank=True)
    company = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=200, blank=True)
    start_year = models.PositiveSmallIntegerField(null=True, blank=True)
    start_month = models.PositiveSmallIntegerField(null=True, blank=True)
    end_year = models.PositiveSmallIntegerField(null=True, blank=True)
    end_month = models.PositiveSmallIntegerField(null=True, blank=True)
    is_current = models.BooleanField(default=False)
    date_precision = models.CharField(max_length=10, blank=True)
    months = models.PositiveIntegerField(null=True, blank=True)
    description = models.TextField(blank=True)
    ordinal = models.PositiveSmallIntegerField(default=0)
    skill_ids = ListField()
    flags = ListField()

    class Meta(_ChildRecord.Meta):
        ordering = ["ordinal"]

    def fingerprint(self) -> str:
        return f"exp:{self.title.lower()}|{self.company.lower()}"


class Education(_ChildRecord):
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="education")
    institution = models.CharField(max_length=200, blank=True)
    degree = models.CharField(max_length=200, blank=True)
    degree_level = models.CharField(max_length=20, blank=True)
    field = models.CharField(max_length=200, blank=True)
    start_year = models.PositiveSmallIntegerField(null=True, blank=True)
    end_year = models.PositiveSmallIntegerField(null=True, blank=True)

    def fingerprint(self) -> str:
        return f"edu:{self.institution.lower()}|{self.degree.lower()}"


class CandidateSkill(_ChildRecord):
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="skills")
    skill = models.ForeignKey(
        "taxonomy.Skill", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    name = models.CharField(max_length=120)
    raw_text = models.CharField(max_length=120, blank=True)
    months = models.PositiveIntegerField(null=True, blank=True)
    last_used_year = models.PositiveSmallIntegerField(null=True, blank=True)

    def fingerprint(self) -> str:
        return f"skill:{self.name.lower()}"


class Certification(_ChildRecord):
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name="certifications"
    )
    name = models.CharField(max_length=300)

    def fingerprint(self) -> str:
        return f"cert:{self.name.lower()}"


class CorrectionLog(TenantModel):
    """Every human edit. Feeds parsing-quality metrics (edits per profile, by field)."""

    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="corrections")
    field_path = models.CharField(max_length=120)
    old_value = models.JSONField(null=True)
    new_value = models.JSONField(null=True)
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    reason = models.CharField(max_length=300, blank=True)
    parser = models.CharField(max_length=10, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ["-created_at"]


class MergeSuggestion(TenantModel):
    class Status(models.TextChoices):
        OPEN = "open"
        MERGED = "merged"
        DISMISSED = "dismissed"

    candidate_a = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="+")
    candidate_b = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="+")
    reason = models.CharField(max_length=200)
    score = models.FloatField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta(TenantModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["candidate_a", "candidate_b"], name="uniq_merge_pair")
        ]
