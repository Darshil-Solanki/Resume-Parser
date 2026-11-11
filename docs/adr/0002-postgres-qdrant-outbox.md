# ADR-0002: The relational database as source of truth, a vector index as a mirror via a transactional outbox

- Status: Accepted; amended by ADR-0007 (SQLite default) and ADR-0008 (database vector backend default)

## Context
We need structured filters, keyword full-text search and filtered dense-vector search. pgvector would keep everything in one store. A dedicated vector database gives better filtered ANN (payload indexes, tenant-aware indexing, quantization), and it also demonstrates dual-store consistency engineering.

## Decision
- The relational database holds all authoritative data, structured filters and full-text search. On PostgreSQL that is `tsvector` + GIN and `pg_trgm`; on SQLite (the default, see ADR-0007) it is an FTS5 table with bm25 ranking.
- The vector index holds embedding chunks tagged with `org_id`. Two backends share one interface (`apps/search/vector.py`): a table in the main database searched exactly with numpy (default, no extra service), or Qdrant (payload indexes, tenant-aware indexing, quantization) for larger datasets.
- Writes go to the database and an `OutboxEvent` in one transaction. A relay task upserts chunks using deterministic IDs (`uuid5`), which makes retries idempotent.
- Search hydrates results from the database and re-applies filters and the access scope, so stale vector hits are dropped.
- `reindex_qdrant` rebuilds the index from the database at any time (Qdrant: blue/green collections behind an alias).

## Consequences
- Eventual consistency (seconds) between the stores; outbox lag is exposed as a metric. With Qdrant, one more service to operate.
- If the vector index is unavailable, search degrades to keyword-only and shows a banner instead of failing.
