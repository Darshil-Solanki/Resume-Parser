# ADR-0007: SQLite by default, PostgreSQL when `DATABASE_URL` is set

- Status: Accepted

## Context
A fresh checkout should run with nothing more than Python, a virtualenv and `pip`, with no database server to install. Production still wants PostgreSQL's concurrency, Row-Level Security and full-text search.

## Decision
- `config/settings/base.py` uses SQLite (`SQLITE_PATH`, default `./db.sqlite3`) unless `DATABASE_URL` is set. Setting `DATABASE_URL=postgres://…` switches to PostgreSQL. Tests use in-memory SQLite unless `TEST_DATABASE_URL` is set, and CI runs the suite on both engines.
- SQLite runs in WAL mode with `transaction_mode=IMMEDIATE` and a 30 s busy timeout. The web process, the Celery workers and beat can then share one file: writers queue instead of failing mid-transaction.
- Postgres-specific features sit behind portable seams:

| Concern | PostgreSQL | SQLite |
|---|---|---|
| List columns (`apps/core/fields.ListField`) | `jsonb` + GIN, `__overlap` → `?\|` | JSON text, `__overlap` → `json_each` |
| Keyword search (`apps/search/keyword.py`) | weighted `tsvector`, `websearch_to_tsquery`, `ts_rank_cd` | FTS5 table (porter stemmer), bm25 with the same A/B/C weights; a trigger deletes rows on candidate deletion |
| Merge-suggestion name prefilter | `pg_trgm` similarity | name-token prefilter; the fuzzy ratio decides in both cases |
| Audit log append-only | plpgsql trigger (UPDATE/DELETE/TRUNCATE) | `RAISE(ABORT)` triggers (UPDATE/DELETE) |
| Audit chain serialisation | `pg_advisory_xact_lock` | IMMEDIATE transactions already serialise writers |
| Row-Level Security | policies + `app.org_id` per request | **not available** |
| Outbox claiming | `SELECT … FOR UPDATE SKIP LOCKED` | ignored by SQLite; relay upserts are idempotent (deterministic point IDs) |

## Consequences
- On SQLite, tenant isolation relies on the application layer alone (`TenantManager`, scoped lookups, the generated isolation test). Postgres RLS is defence in depth and has no SQLite equivalent. Multi-tenant production deployments with real data should use PostgreSQL (see `docs/readme.md`, "Using PostgreSQL").
- SQLite has a single writer. That is fine for development, demos and small single-host installs, but it caps ingestion throughput under concurrent workers.
- Keyword ranking differs between the engines (bm25 vs cover density), so `eval_search` records the engine in its report. On the synthetic `ranking_v1` set, both engines score the same: keyword nDCG@10 0.592, hybrid 0.94.
- Every Postgres-only path stays tested in CI's `postgres` matrix leg.
