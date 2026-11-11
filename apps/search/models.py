from django.conf import settings
from django.db import models

from apps.core.models import TenantModel


class SavedSearch(TenantModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_searches"
    )
    name = models.CharField(max_length=120)
    query_text = models.CharField(max_length=500, blank=True)
    filters = models.JSONField(default=dict, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def querystring(self) -> str:
        """URL query string that reopens this search."""
        from urllib.parse import urlencode

        params: dict[str, str] = {}
        if self.query_text:
            params["q"] = self.query_text
        params.update({str(k): str(v) for k, v in (self.filters or {}).items()})
        return urlencode(params)


class VectorChunk(models.Model):
    """One embedded chunk of a candidate profile (``VECTOR_BACKEND=sqlite``). A mirror like the
    Qdrant collection: rebuilt from candidates at any time, always queried by ``org_id``."""

    id = models.UUIDField(primary_key=True)  # uuid5(candidate_id, chunk_key), as in Qdrant
    org_id = models.UUIDField()
    candidate_id = models.UUIDField()
    chunk_type = models.CharField(max_length=20)
    chunk_key = models.CharField(max_length=80)
    experience_id = models.CharField(max_length=40, blank=True, default="")
    skill_ids = models.JSONField(default=list, blank=True)
    total_exp_months = models.IntegerField(default=0)
    country = models.CharField(max_length=120, blank=True)
    degree_level = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=20)
    embed_model = models.CharField(max_length=80)
    vector = models.BinaryField()  # float32 little-endian, EMBEDDING_DIM values

    class Meta:
        indexes = [
            models.Index(fields=["org_id", "status"], name="vchunk_org_status"),
            models.Index(fields=["candidate_id"], name="vchunk_candidate"),
        ]

    def __str__(self) -> str:
        return f"{self.candidate_id}:{self.chunk_key}"
