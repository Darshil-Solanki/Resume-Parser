from django.conf import settings
from django.db import models

from apps.core.models import TenantModel


class DocumentSource(models.TextChoices):
    UPLOAD = "upload", "Upload"
    EMAIL_FORWARD = "email_forward", "Email forward"
    GMAIL = "gmail", "Gmail"


class LegalBasis(models.TextChoices):
    CONSENT = "consent", "Candidate consent"
    CANDIDATE_APPLIED = "candidate_applied", "Candidate applied"
    LEGITIMATE_INTEREST = "legitimate_interest", "Legitimate interest"
    RECRUITER_FORWARDED = "recruiter_forwarded", "Forwarded by recruiter"


class DocumentState(models.TextChoices):
    RECEIVED = "received", "Received"
    VALIDATED = "validated", "Validated"
    TEXT_EXTRACTED = "text_extracted", "Text extracted"
    PARSED = "parsed", "Parsed"
    INDEXED = "indexed", "Indexed"
    READY = "ready", "Ready"
    NEEDS_REVIEW = "needs_review", "Needs review"
    REJECTED = "rejected", "Rejected"
    FAILED = "failed", "Failed"


TERMINAL_STATES = frozenset(
    {DocumentState.READY, DocumentState.NEEDS_REVIEW, DocumentState.REJECTED, DocumentState.FAILED}
)


class Document(TenantModel):
    candidate = models.ForeignKey(
        "candidates.Candidate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="documents",
    )
    source = models.CharField(max_length=20, choices=DocumentSource.choices)
    source_message_id = models.UUIDField(null=True, blank=True)
    legal_basis = models.CharField(max_length=30, choices=LegalBasis.choices)
    original_filename = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=120)
    size_bytes = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    storage_key = models.CharField(max_length=300)
    wrapped_dek = models.TextField(blank=True)  # emptied on crypto-shred
    key_id = models.CharField(max_length=32)
    state = models.CharField(
        max_length=20, choices=DocumentState.choices, default=DocumentState.RECEIVED, db_index=True
    )
    state_changed_at = models.DateTimeField(auto_now_add=True)
    error_code = models.CharField(max_length=50, blank=True)
    error_detail = models.CharField(max_length=500, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    flags = models.JSONField(default=dict, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["org", "sha256"], name="uniq_document_org_sha256")
        ]
        indexes = [models.Index(fields=["org", "state", "state_changed_at"])]

    def __str__(self) -> str:
        return self.original_filename

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES


class ProcessingRun(TenantModel):
    class Status(models.TextChoices):
        STARTED = "started"
        SUCCEEDED = "succeeded"
        RETRYING = "retrying"
        FAILED = "failed"
        REJECTED = "rejected"
        SKIPPED = "skipped"

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="runs")
    stage = models.CharField(max_length=30)
    status = models.CharField(max_length=20, choices=Status.choices)
    attempt = models.PositiveSmallIntegerField(default=1)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    error_code = models.CharField(max_length=50, blank=True)
    error_detail = models.CharField(max_length=500, blank=True)
    pipeline_version = models.CharField(max_length=20)
    details = models.JSONField(default=dict, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ["started_at"]


class ExtractedText(TenantModel):
    class Method(models.TextChoices):
        PYMUPDF = "pymupdf"
        DOCX = "docx"
        LIBREOFFICE = "libreoffice"
        PLAINTEXT = "plaintext"
        OCR = "ocr"

    document = models.OneToOneField(Document, on_delete=models.CASCADE, related_name="text")
    text = models.TextField()
    page_count = models.PositiveSmallIntegerField(default=1)
    method = models.CharField(max_length=20, choices=Method.choices)
    language = models.CharField(max_length=12, default="unknown")
    char_count = models.PositiveIntegerField()
    simhash = models.BigIntegerField(db_index=True)
    # [{"page": 1, "start": 0, "end": 1234}] char offsets of each page within ``text``
    page_spans = models.JSONField(default=list)
    flags = models.JSONField(default=dict, blank=True)
