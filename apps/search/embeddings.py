"""Text embeddings. fastembed (ONNX, CPU) in dev/prod; a deterministic hashing embedder in
tests so CI never downloads models."""

import contextlib
import hashlib
import itertools
import math
import re
from functools import lru_cache
from typing import Protocol

from django.conf import settings
from django.core.cache import cache

from apps.core.cache import CACHE_ERRORS

# bge models expect this prefix on queries (not on documents).
BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedder:
    def __init__(self, model: str, dim: int, cache_dir: str) -> None:
        from fastembed import TextEmbedding

        self.name, self.dim = model, dim
        self._model = TextEmbedding(model, cache_dir=cache_dir)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(texts, batch_size=32)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.embed([BGE_QUERY_PREFIX + text]))).tolist()


class HashEmbedder:
    """Feature-hashing bag of words + bigrams, L2-normalized. Deterministic, dependency-free;
    good enough to exercise the vector path in tests (not for quality evals)."""

    name = "hash-384"
    dim = 384

    def _vec(self, text: str) -> list[float]:
        tokens = re.findall(r"[a-z0-9+#.]+", text.lower())
        feats = tokens + [f"{a} {b}" for a, b in itertools.pairwise(tokens)]
        v = [0.0] * self.dim
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1.0 if (h >> 32) & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    if settings.EMBEDDER == "hash":
        return HashEmbedder()
    return FastEmbedder(
        settings.EMBEDDING_MODEL, settings.EMBEDDING_DIM, settings.FASTEMBED_CACHE_PATH
    )


def embed_query_cached(text: str) -> list[float]:
    emb = get_embedder()
    key = "qemb:" + hashlib.sha256(f"{emb.name}|{text}".encode()).hexdigest()
    try:
        hit = cache.get(key)
    except CACHE_ERRORS:  # cache down: just compute it
        return list(emb.embed_query(text))
    if hit is None:
        hit = emb.embed_query(text)
        with contextlib.suppress(*CACHE_ERRORS):
            cache.set(key, hit, timeout=24 * 3600)
    return list(hit)
