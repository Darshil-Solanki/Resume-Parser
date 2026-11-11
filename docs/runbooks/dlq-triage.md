# Failed documents (DLQ) triage

1. Open Documents → "Failed / rejected". `failed` means retries were exhausted; `rejected` means the input is bad and needs no action.
2. Open a document → Processing history shows the stage, attempt and error code.
3. Act on the cause:

   | Error | Action |
   |---|---|
   | `storage_unavailable` / `scanner_unavailable` / `extraction_timeout` | Fix the dependency (worker), then press **Reprocess** |
   | `internal_error` | Find the stack trace in `project/logs/worker.jsonl` (or Sentry if configured); fix, deploy, then reprocess |
   | Many failures at once | Check that Redis and the worker are running and read the worker log |

4. The reaper re-enqueues documents stuck for more than 30 minutes, up to 3 times, before marking them failed.
