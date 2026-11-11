# ADR-0001: Django modular monolith

- Status: Accepted

## Context
A Modular monolith for simplicity. The system should still be able to split into separate services later if load requires it.

## Decision
- The system is one Django 5.2 LTS project with domain apps under `apps/`.
- Each app exposes `services.py` (writes) and `selectors.py` (reads). The web layer (`apps/web`) is thin, and `tasks.py` holds thin Celery wrappers.
- Cross-app boundaries are enforced by import-linter contracts (`.importlinter`) in CI.
- Asynchronous work runs on Celery workers that use the same codebase but separate queues.

## Consequences
- One deployable unit, one database transaction boundary and simple local development.
- These seams can be extracted into services: `parsing`/extraction (already isolated on its own Celery queue), `search` (an interface over the database and a vector index) and `ai` providers.

