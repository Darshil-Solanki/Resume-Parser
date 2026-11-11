# LLM quota exhausted / provider down

**What degrades automatically:**
- Parsing falls back to the rule parser, marks profiles `needs_review` and sets `llm_pending`. `ingestion.llm_backfill` (every 15 min) re-parses them once quota returns, keeping `LLM_BACKFILL_RESERVE` free.
- Match runs complete with the baseline ranking, labelled "AI ranking unavailable". `matching.resume_pending` (hourly) finishes them, or press **Retry AI scoring** on the run page.
- Natural-language search uses the rule-based query parser.

**What to check:**
- The `ai_llmusage` table (Django admin) or, if metrics are enabled, `ri_llm_calls_last_hour` on `/metrics`.
- The free-tier limits in the Gemini docs, which change over time.
- Tune `LLM_GLOBAL_RPM`, `LLM_GLOBAL_RPD`, `LLM_ORG_DAILY_LIMIT` and `MATCH_AI_SHORTLIST`.
