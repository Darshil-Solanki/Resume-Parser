"""Vector index access. Two interchangeable backends with the same interface:

* ``SqliteVectorRepository`` (``VECTOR_BACKEND=sqlite``, the default): chunk vectors stored in
  the main database and searched by exact (brute-force) cosine similarity with numpy. No
  extra service; ideal for small installs and demos (a few thousand candidates).
* ``QdrantRepository`` (``VECTOR_BACKEND=qdrant``): a Qdrant server with payload indexes,
  int8 quantization and blue/green collections behind an alias. For larger datasets.

``get_repository()`` returns the configured one. Each is the ONLY client of its store and
every query carries an ``org_id`` filter (tenant isolation).
"""

import re
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import structlog
from django.conf import settings
from qdrant_client import QdrantClient, models

from apps.candidates.models import Candidate, CandidateSkill, Education, Experience
from apps.search.embeddings import get_embedder

log = structlog.get_logger(__name__)
POINT_NS = uuid.UUID("6f1c2f3e-7a0e-4bb1-9a53-0a3f6c1d2e11")


class VectorStoreUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class Chunk:
    key: str
    chunk_type: str
    text: str
    experience_id: str | None = None


def build_chunks(c: Candidate) -> list[Chunk]:
    """Chunks never contain names or contact details (they are not ranking signals)."""
    skills = list(
        CandidateSkill.objects.for_org(c.org_id).filter(candidate=c).values_list("name", flat=True)
    )
    exps = list(Experience.objects.for_org(c.org_id).filter(candidate=c))
    titles = ", ".join(dict.fromkeys(e.title for e in exps))
    chunks = [
        Chunk(
            "summary",
            "summary",
            f"{c.headline}\n{c.current_title}\nRoles: {titles}\nSkills: {', '.join(skills)}"
            f"\n{c.summary[:1000]}".strip(),
        )
    ]
    for e in exps:
        chunks.append(
            Chunk(
                f"exp:{e.pk}",
                "experience",
                f"{e.title} at {e.company}\n{e.description[:1800]}",
                str(e.pk),
            )
        )
    edu = [
        f"{x.degree} {x.field}".strip()
        for x in Education.objects.for_org(c.org_id).filter(candidate=c)
    ]
    if any(edu):
        chunks.append(Chunk("education", "education", "; ".join(e for e in edu if e)))
    return chunks


def candidate_payload(c: Candidate) -> dict[str, Any]:
    """Filterable metadata stored with every chunk (mirrors the relational filters)."""
    skill_ids = sorted(
        set(
            CandidateSkill.objects.for_org(c.org_id)
            .filter(candidate=c, skill_id__isnull=False)
            .values_list("skill_id", flat=True)
        )
    )
    return {
        "org_id": str(c.org_id),
        "candidate_id": str(c.pk),
        "skill_ids": skill_ids,
        "total_exp_months": c.total_experience_months,
        "country": (c.location_country or "").lower(),
        "degree_level": c.highest_degree_level,
        "status": c.status,
        "embed_model": get_embedder().name,
    }


def embed_candidate(c: Candidate) -> tuple[list[Chunk], list[list[float]], dict[str, Any]]:
    chunks = build_chunks(c)
    vectors = get_embedder().embed_documents([ch.text for ch in chunks])
    return chunks, vectors, candidate_payload(c)


def months_range(filters: dict[str, Any]) -> tuple[int | None, int | None]:
    from apps.candidates.selectors import years_to_months

    lo = years_to_months(filters["min_years"]) if filters.get("min_years") else None
    hi = years_to_months(filters["max_years"]) if filters.get("max_years") else None
    return lo, hi


def point_id(candidate_id: Any, key: str) -> str:
    return str(uuid.uuid5(POINT_NS, f"{candidate_id}:{key}"))


@lru_cache(maxsize=1)
def _client() -> QdrantClient:
    url = settings.QDRANT_URL
    if url == ":memory:":
        return QdrantClient(location=":memory:")
    return QdrantClient(url=url, api_key=settings.QDRANT_API_KEY, timeout=10)


def reset_client() -> None:
    _client.cache_clear()


class QdrantRepository:
    def __init__(self, collection: str | None = None) -> None:
        self.client = _client()
        self.alias = settings.QDRANT_COLLECTION_ALIAS
        self.collection = collection or self.alias

    # --- collection management --------------------------------------------------------------
    def ensure(self) -> None:
        try:
            if self.client.collection_exists(self.collection):
                return
            aliases = {a.alias_name for a in self.client.get_aliases().aliases}
            if self.collection in aliases:
                return
            target = f"{self.alias}_v1" if self.collection == self.alias else self.collection
            if self.client.collection_exists(target):
                return
            self.create_collection(target)
            if self.collection == self.alias:
                self.client.update_collection_aliases(
                    change_aliases_operations=[
                        models.CreateAliasOperation(
                            create_alias=models.CreateAlias(
                                collection_name=target, alias_name=self.alias
                            )
                        )
                    ]
                )
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc

    def create_collection(self, name: str) -> None:
        self.client.create_collection(
            name,
            vectors_config=models.VectorParams(
                size=get_embedder().dim, distance=models.Distance.COSINE
            ),
            quantization_config=models.ScalarQuantization(
                scalar=models.ScalarQuantizationConfig(type=models.ScalarType.INT8, always_ram=True)
            ),
        )
        indexes: list[tuple[str, Any]] = [
            (
                "org_id",
                models.KeywordIndexParams(type=models.KeywordIndexType.KEYWORD, is_tenant=True),
            ),
            ("candidate_id", models.PayloadSchemaType.KEYWORD),
            ("skill_ids", models.PayloadSchemaType.INTEGER),
            ("total_exp_months", models.PayloadSchemaType.INTEGER),
            ("country", models.PayloadSchemaType.KEYWORD),
            ("degree_level", models.PayloadSchemaType.KEYWORD),
            ("status", models.PayloadSchemaType.KEYWORD),
        ]
        for field, schema in indexes:
            self.client.create_payload_index(name, field, field_schema=schema)

    # --- writes ------------------------------------------------------------------------------
    def upsert_candidate(self, c: Candidate) -> int:
        chunks, vectors, base = embed_candidate(c)
        points = [
            models.PointStruct(
                id=point_id(c.pk, ch.key),
                vector=v,
                payload={
                    **base,
                    "chunk_type": ch.chunk_type,
                    "chunk_key": ch.key,
                    "experience_id": ch.experience_id,
                },
            )
            for ch, v in zip(chunks, vectors, strict=True)
        ]
        try:
            self.ensure()
            # Remove chunks that no longer exist (e.g. a deleted experience), then upsert.
            self.client.delete(
                self.collection,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[_match("org_id", str(c.org_id)), _match("candidate_id", str(c.pk))],
                        must_not=[models.HasIdCondition(has_id=[p.id for p in points])],
                    )
                ),
            )
            self.client.upsert(self.collection, points=points, wait=True)
        except VectorStoreUnavailableError:
            raise
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc
        return len(points)

    def delete_candidate(self, org_id: Any, candidate_id: Any) -> None:
        try:
            self.ensure()
            self.client.delete(
                self.collection,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            _match("org_id", str(org_id)),
                            _match("candidate_id", str(candidate_id)),
                        ]
                    )
                ),
            )
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc

    def delete_org(self, org_id: Any) -> None:
        self.ensure()
        self.client.delete(
            self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(must=[_match("org_id", str(org_id))])
            ),
        )

    # --- reads ------------------------------------------------------------------------------
    def search(
        self,
        *,
        org_id: Any,
        vector: list[float],
        filters: dict[str, Any],
        limit: int,
        group_size: int = 3,
    ) -> list[tuple[str, float, list[dict[str, Any]]]]:
        """Returns [(candidate_id, best_score, [hit payloads])] grouped by candidate."""
        must: list[Any] = [_match("org_id", str(org_id)), _match("status", "active")]
        for sid in filters.get("skills_all") or []:
            must.append(_match("skill_ids", sid))
        if filters.get("skills_any"):
            must.append(
                models.FieldCondition(
                    key="skill_ids", match=models.MatchAny(any=filters["skills_any"])
                )
            )
        lo, hi = months_range(filters)
        rng = {k: v for k, v in (("gte", lo), ("lte", hi)) if v is not None}
        if rng:
            must.append(models.FieldCondition(key="total_exp_months", range=models.Range(**rng)))
        if filters.get("country"):
            must.append(_match("country", filters["country"].lower()))
        try:
            self.ensure()
            groups = self.client.query_points_groups(
                self.collection,
                query=vector,
                group_by="candidate_id",
                limit=limit,
                group_size=group_size,
                query_filter=models.Filter(must=must),
                with_payload=["chunk_type", "experience_id", "chunk_key"],
            )
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc
        out = []
        for g in groups.groups:
            hits = [{"score": h.score, **(h.payload or {})} for h in g.hits]
            out.append((str(g.id), max(h["score"] for h in hits), hits))
        return out

    def count(self, org_id: Any) -> int:
        self.ensure()
        return self.client.count(
            self.collection,
            count_filter=models.Filter(must=[_match("org_id", str(org_id))]),
            exact=True,
        ).count

    def count_candidate(self, candidate_id: Any) -> int:
        """Points left for one candidate in ANY org (erasure verification)."""
        try:
            self.ensure()
            return self.client.count(
                self.collection,
                count_filter=models.Filter(must=[_match("candidate_id", str(candidate_id))]),
                exact=True,
            ).count
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc

    def rebuild(self, *, keep_old: bool = False) -> str:
        """Blue/green rebuild: index every active candidate into ``<alias>_vN+1``, then
        atomically repoint the alias and drop the previous collection."""
        alias = settings.QDRANT_COLLECTION_ALIAS
        self.ensure()
        client = self.client
        current = next(
            (a.collection_name for a in client.get_aliases().aliases if a.alias_name == alias), None
        )
        version = int(m.group(1)) if current and (m := re.search(r"_v(\d+)$", current)) else 0
        target = f"{alias}_v{version + 1}"
        if client.collection_exists(target):
            client.delete_collection(target)
        self.create_collection(target)
        writer = QdrantRepository(collection=target)
        n = 0
        for c in Candidate.objects.unscoped().filter(status=Candidate.Status.ACTIVE).iterator():
            writer.upsert_candidate(c)
            n += 1
        ops: list[Any] = [
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(collection_name=target, alias_name=alias)
            )
        ]
        if current:
            ops.insert(
                0, models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias))
            )
        client.update_collection_aliases(change_aliases_operations=ops)
        if current and not keep_old:
            client.delete_collection(current)
        dropped = f" (dropped {current})" if current and not keep_old else ""
        return f"Indexed {n} candidates into {target}; alias {alias} -> {target}{dropped}"


_VERSION_KEY = "vectorchunks:version:{org}"
_MATRIX_CACHE: "OrderedDict[str, tuple[int, dict[str, Any]]]" = OrderedDict()
_MATRIX_CACHE_ORGS = 4


def _org_version(org_id: Any) -> int:
    """Shared (Redis) version of an org's chunks; -1 when the cache is unreachable."""
    from django.core.cache import cache

    try:
        return int(cache.get(_VERSION_KEY.format(org=org_id)) or 0)
    except Exception:
        return -1


def _bump_org_version(org_id: Any) -> None:
    from django.core.cache import cache

    key = _VERSION_KEY.format(org=org_id)

    def bump() -> None:
        try:
            cache.add(key, 0, timeout=None)
            cache.incr(key)
        except Exception as exc:  # cache down: readers see -1 and never reuse a matrix
            log.warning("vectors.version_bump_failed", error=str(exc)[:200])

    # Now (invalidates other processes' copies) and again after commit (a copy loaded between
    # the two would contain pre-commit rows).
    bump()
    from django.db import transaction

    transaction.on_commit(bump)


class SqliteVectorRepository:
    """Chunk vectors in the relational database (``search.VectorChunk``), exact cosine search.

    Works on SQLite and PostgreSQL. Each process keeps the normalised vector matrix of up to
    four organizations in memory and reloads it when the org's shared version (bumped on every
    write) changes, so a search is one matrix-vector product: exact nearest neighbours, a few
    milliseconds for thousands of candidates.
    """

    def ensure(self) -> None:
        return None

    def upsert_candidate(self, c: Candidate) -> int:
        import numpy as np
        from django.db import transaction

        from apps.search.models import VectorChunk

        chunks, vectors, base = embed_candidate(c)
        rows = [
            VectorChunk(
                id=point_id(c.pk, ch.key),
                org_id=c.org_id,
                candidate_id=c.pk,
                chunk_type=ch.chunk_type,
                chunk_key=ch.key,
                experience_id=ch.experience_id or "",
                skill_ids=base["skill_ids"],
                total_exp_months=base["total_exp_months"],
                country=base["country"],
                degree_level=base["degree_level"] or "",
                status=base["status"],
                embed_model=base["embed_model"],
                vector=np.asarray(v, dtype=np.float32).tobytes(),
            )
            for ch, v in zip(chunks, vectors, strict=True)
        ]
        try:
            with transaction.atomic():
                VectorChunk.objects.filter(org_id=c.org_id, candidate_id=c.pk).delete()
                VectorChunk.objects.bulk_create(rows)
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc
        _bump_org_version(c.org_id)
        return len(rows)

    def delete_candidate(self, org_id: Any, candidate_id: Any) -> None:
        from apps.search.models import VectorChunk

        try:
            VectorChunk.objects.filter(org_id=org_id, candidate_id=candidate_id).delete()
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc
        _bump_org_version(org_id)

    def delete_org(self, org_id: Any) -> None:
        from apps.search.models import VectorChunk

        VectorChunk.objects.filter(org_id=org_id).delete()
        _bump_org_version(org_id)

    @staticmethod
    def _load(org_id: Any) -> dict[str, Any]:
        import numpy as np

        from apps.search.models import VectorChunk

        rows = list(
            VectorChunk.objects.filter(org_id=org_id, status="active").values_list(
                "candidate_id",
                "chunk_type",
                "experience_id",
                "chunk_key",
                "skill_ids",
                "total_exp_months",
                "country",
                "vector",
            )
        )
        if rows:
            flat = np.frombuffer(b"".join(r[7] for r in rows), dtype=np.float32)
            matrix = flat.reshape(len(rows), -1).copy()
            norms = np.linalg.norm(matrix, axis=1)
            matrix /= np.where(norms == 0, 1.0, norms)[:, None]
        else:
            matrix = np.zeros((0, 0), dtype=np.float32)
        return {
            "meta": [(str(r[0]), r[1], r[2] or None, r[3]) for r in rows],
            "skills": [frozenset(r[4] or []) for r in rows],
            "months": np.asarray([r[5] for r in rows], dtype=np.int64),
            "country": np.asarray([r[6] for r in rows], dtype=object),
            "matrix": matrix,
        }

    def _org_data(self, org_id: Any) -> dict[str, Any]:
        key, version = str(org_id), _org_version(org_id)
        cached = _MATRIX_CACHE.get(key)
        if version >= 0 and cached is not None and cached[0] == version:
            _MATRIX_CACHE.move_to_end(key)
            return cached[1]
        data = self._load(org_id)
        if version >= 0:
            _MATRIX_CACHE[key] = (version, data)
            _MATRIX_CACHE.move_to_end(key)
            while len(_MATRIX_CACHE) > _MATRIX_CACHE_ORGS:
                _MATRIX_CACHE.popitem(last=False)
        return data

    def search(
        self,
        *,
        org_id: Any,
        vector: list[float],
        filters: dict[str, Any],
        limit: int,
        group_size: int = 3,
    ) -> list[tuple[str, float, list[dict[str, Any]]]]:
        import numpy as np

        try:
            data = self._org_data(org_id)
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc
        n = len(data["meta"])
        if n == 0:
            return []
        mask = np.ones(n, dtype=bool)
        lo, hi = months_range(filters)
        if lo is not None:
            mask &= data["months"] >= lo
        if hi is not None:
            mask &= data["months"] <= hi
        if filters.get("country"):
            mask &= data["country"] == filters["country"].lower()
        need_all = set(filters.get("skills_all") or [])
        need_any = set(filters.get("skills_any") or [])
        if need_all or need_any:
            mask &= np.fromiter(
                (need_all <= sk and (not need_any or bool(need_any & sk)) for sk in data["skills"]),
                dtype=bool,
                count=n,
            )
        valid = int(mask.sum())
        if valid == 0:
            return []
        q = np.asarray(vector, dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        scores = data["matrix"] @ q
        scores[~mask] = -np.inf
        # Only the best chunks can make the top `limit` candidates: partial sort, then group.
        k = min(valid, max(limit * group_size * 4, 1))
        top = np.argpartition(-scores, k - 1)[:k]
        top = top[np.argsort(-scores[top])]
        groups: dict[str, list[dict[str, Any]]] = {}
        for i in top:
            cid, chunk_type, experience_id, chunk_key = data["meta"][i]
            hits = groups.setdefault(cid, [])
            if len(hits) < group_size:
                hits.append(
                    {
                        "score": float(scores[i]),
                        "chunk_type": chunk_type,
                        "experience_id": experience_id,
                        "chunk_key": chunk_key,
                    }
                )
        ranked = list(groups.items())[:limit]
        return [(cid, hits[0]["score"], hits) for cid, hits in ranked]

    def count(self, org_id: Any) -> int:
        from apps.search.models import VectorChunk

        return VectorChunk.objects.filter(org_id=org_id).count()

    def count_candidate(self, candidate_id: Any) -> int:
        from apps.search.models import VectorChunk

        try:
            return VectorChunk.objects.filter(candidate_id=candidate_id).count()
        except Exception as exc:
            raise VectorStoreUnavailableError(str(exc)) from exc

    def rebuild(self, *, keep_old: bool = False) -> str:
        from apps.search.models import VectorChunk

        org_ids = set(VectorChunk.objects.values_list("org_id", flat=True).distinct())
        VectorChunk.objects.all().delete()
        for org_id in org_ids:
            _bump_org_version(org_id)
        n = 0
        for c in Candidate.objects.unscoped().filter(status=Candidate.Status.ACTIVE).iterator():
            self.upsert_candidate(c)
            n += 1
        return f"Indexed {n} candidates into the database vector table"


VectorRepository = QdrantRepository | SqliteVectorRepository


def get_repository() -> VectorRepository:
    if settings.VECTOR_BACKEND == "qdrant":
        return QdrantRepository()
    return SqliteVectorRepository()


def _match(key: str, value: Any) -> models.FieldCondition:
    return models.FieldCondition(key=key, match=models.MatchValue(value=value))
