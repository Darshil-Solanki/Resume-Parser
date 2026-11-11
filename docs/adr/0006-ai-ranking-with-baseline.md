# ADR-0006: AI-generated ranking with a deterministic baseline

- Status: Accepted. The product requirement is an AI-generated ranking.

## Decision
Ranking runs as a funnel:
1. Hybrid retrieval returns the top 200 candidates.
2. A deterministic baseline scorer keeps the top N (30, capped by remaining quota).
3. Gemini scores each shortlisted candidate individually against the confirmed requirements on an absolute rubric.

Safeguards:
- **Blinded cards:** no name, contact details, institution names, graduation years or IDs, only an alias.
- **Strict output schema**, with every evidence quote verified against stored text. Unverified quotes are removed and the affected requirement is downgraded.
- **Flags:** protected-attribute mentions are flagged, and AI vs baseline disagreement adds a "review recommended" badge.
- **Reproducibility:** temperature 0, with cached and stored raw and validated outputs, so a rendered run is reproducible.
- **Fallback:** baseline ranking, clearly labelled.
- **No auto-reject.** Feedback is stored separately from scores.

## Consequences
- Better nuance and narrative explanations, at the cost of quota, latency, non-determinism across reruns and harder auditing.
- An eval gate decides whether the AI ranker stays the default: AI nDCG@10 must reach the baseline + 5% on `ranking_v1`. Counterfactual and prompt-injection suites run against the AI ranker.
