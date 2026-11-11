# Document pipeline

```mermaid
stateDiagram-v2
    [*] --> received: upload / email (sync intake checks, encrypt, store)
    received --> validated: validate (ClamAV, PDF/zip checks)
    validated --> text_extracted: extract (worker, untrusted input)
    text_extracted --> parsed: parse (rules + Gemini, evidence check)
    parsed --> indexed: index (dedupe/link candidate, FTS, outbox -> vector index)
    indexed --> ready
    indexed --> needs_review: low confidence / rules-only / hidden text / injection / duplicate
    received --> rejected: permanent error
    validated --> rejected
    text_extracted --> rejected
    parsed --> rejected: suppressed
    received --> failed: retries exhausted
    failed --> received: admin retry
    ready --> received: reprocess
    needs_review --> received: reprocess
```

- **Idempotency:** every transition is a conditional `UPDATE ... WHERE state = expected`. A duplicate delivery finds the document in a different state and is skipped.
- **Retries:** transient errors back off exponentially with full jitter (base 10 s, cap 10 min, 5 retries), then the document goes to `failed` (the DLQ tab).
- **Reaper:** documents stuck in a non-terminal state for more than 30 minutes are re-enqueued (at most 3 times), then marked `failed`.
- **Queues:**

  | Queue | Used for |
  |---|---|
  | `ingest` | validation |
  | `extract` | text extraction (CPU) |
  | `parse_llm` | parsing and ranking (rate-limited) |
  | `embed` | outbox relay, embeddings |
  | `index` | indexing |
  | `maintenance` | retention, purges |
  | `default` | everything else |
- **Error codes:** see `apps/ingestion/errors.py`. Each one has a user-facing message.
