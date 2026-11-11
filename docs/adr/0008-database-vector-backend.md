# ADR-0008: Vector search in the main database by default, Qdrant optional

- Status: Accepted

## Context
The showcase host is a small vps. Running a Qdrant server next to gunicorn, a Celery worker and the embedding model costs memory and one more service to operate, while the demo dataset is small (hundreds to a few thousand candidates).

## Decision
- `VECTOR_BACKEND=sqlite` (default) stores each embedded chunk in the `search_vectorchunk` table of the main database (float32 bytes plus filter metadata: org, status, skills, years, country). Each process keeps the normalised matrix of up to four organizations in memory, keyed by a per-org version in Redis that every write bumps (immediately and again after commit). A search masks the filters with numpy, scores all chunks in one matrix-vector product (exact cosine similarity), partially sorts and groups the hits per candidate.
- `VECTOR_BACKEND=qdrant` keeps the Qdrant implementation (payload indexes, int8 quantization, blue/green collections) for larger datasets.
- Both implement the same interface (`get_repository()` in `apps/search/vector.py`): upsert, delete, search, count and rebuild. The outbox relay, erasure, evals and `reindex_qdrant` work with either.

## Consequences
- No extra service; backups of the database file include the vectors.
- Exact search scores the same as Qdrant on the synthetic eval (hybrid nDCG@10 0.94). At 5,000 candidates (~25k chunks) a warm semantic query takes ~21 ms (p50) and the matrix uses ~40 MB per process; the first query after a write reloads it (~0.3 s). Cost and memory grow linearly with chunks per org: switch to Qdrant beyond roughly 10k candidates per org.
- Tests run the search and erasure suites against both backends.
