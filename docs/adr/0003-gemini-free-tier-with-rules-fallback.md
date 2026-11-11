# ADR-0003: Gemini free tier for LLM tasks, rule-based fallback, local embeddings

- Status: Accepted

## Context
The project must run at zero API cost. Hugging Face free credits are too small for parsing.

## Decision
- Gemini (Flash model, set by `GEMINI_MODEL`) does structured extraction, NL query parsing, requirement suggestions and AI ranking. It returns Pydantic `response_schema` output at temperature 0.
- It sits behind an `LLMClient` interface, so Groq, HF, Vertex or Ollama can be swapped in by configuration.
- A deterministic rule-based parser (section detection, regex, date parsing and a skills-taxonomy matcher) always runs. It is the fallback when quota is exhausted or the API fails, and the LLM re-parses those documents later.
- Embeddings run locally on CPU with fastembed `bge-small-en-v1.5`.

## Data-handling caveat
The Gemini free tier may use submitted content to improve Google's products. **Only synthetic or consented resumes are used with the free tier.** PII redaction before LLM calls is on by default. `LLM_PROVIDER=none` gives a fully local mode, and real data requires a paid tier or Vertex AI.

## Consequences
- The free-tier RPM/RPD limits, not CPU, cap throughput. Redis-backed per-minute/per-day/per-org quota counters, a response cache keyed by text hash and graceful degradation are mandatory.
