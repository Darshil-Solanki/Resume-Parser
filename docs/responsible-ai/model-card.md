# Ranking system card: AI-assisted candidate ranking

**Version:** baseline `baseline-1.0`, AI prompt `rank_v1`, extraction prompt `extract_v1`. Every match run records the exact versions it used.

## Intended use
- Help recruiters **prioritise review** of candidates against a job's *confirmed* requirements.
- Every ranking is assistive. A human reviews the evidence and makes every decision.

## Out of scope
- Automated rejection, filtering-out, or any decision made without human review. The UI has no bulk-reject action.
- Assessing personality, "culture fit", or anything not written on the resume.
- Use with real candidate data on the Gemini **free tier**, because free-tier data may be used by Google. Use a paid tier or Vertex AI, or run with `LLM_PROVIDER=none`.
- Hiring in jurisdictions with AI-in-hiring obligations (EU AI Act high-risk systems, NYC Local Law 144) without a legal review and an independent bias audit.

## How it works
1. **Retrieval:** hybrid search (database full-text keyword + vector semantic search) using the job description.
2. **Baseline:** a deterministic score built from four components. Default weights:

   | Component | Weight |
   |---|---|
   | Requirement satisfaction | 0.45 |
   | Relevant experience | 0.25 |
   | Semantic similarity | 0.20 |
   | Title alignment | 0.10 |

   Missing must-haves are penalised, filtered out, or only shown, depending on the run setting.
3. **AI ranking:** Gemini scores the top-N baseline candidates **one at a time** against an absolute rubric. Each candidate is presented as a **blinded card**.
4. **Validation** of the AI output:
   - Every evidence quote must appear on the card. Unverified claims become "unknown" and the score is capped at the rubric score.
   - A score of 90 or more requires every must-have to be met with evidence.
   - Mentions of protected attributes are removed and flagged.
   - A large disagreement with the baseline (30+ points or 10+ ranks) adds a "review recommended" badge.
5. **Fallback:** when the AI is unavailable or out of quota, the run shows the baseline ranking, clearly labelled, and AI scoring can resume later.

## Features the AI sees vs never sees

| Sees (blinded card) | Never sees |
|---|---|
| Job titles, employers, durations, bullet points | Name, email, phone, links, address |
| Skills, certifications | Photo, age, date of birth, gender, pronouns |
| Degree level and field | Institution names, graduation/study years |
| Total experience | Candidate id, hidden (white/tiny) text, raw resume text |

The parsers never extract protected attributes in the first place (enforced by the schema and by tests).

## Evaluation (see `evals/reports/`)

| Check | Result | Caveat |
|---|---|---|
| Parsing, rules (synthetic_v1, n=150) | skills F1 0.976, experiences F1 0.981, contacts 100% | Synthetic data written alongside the parser, so optimistic. A real consented gold set is still needed. |
| Search (ranking_v1, n=200, fastembed; same result with the database vector backend and Qdrant) | hybrid nDCG@10 0.94 vs keyword 0.59 | Synthetic. |
| Baseline ranking (n=120, 4 jobs) | nDCG@10 1.0 | Saturated: the synthetic jobs are too easy to separate rankers. |
| AI ranking | **not yet measured** | Needs `GEMINI_API_KEY`. Gate: AI ≥ baseline + 5% nDCG@10, otherwise revert the default to baseline. |
| Counterfactual: name/institution/graduation-year swaps | blinded card byte-identical in 100% of samples | Covered by a CI test. |
| Prompt-injection twin | score delta ≤ 5 | Measured with the deterministic test double, not the real LLM. |

## Known limitations and risks
- LLM judgements are non-deterministic across model versions. Stored outputs make each rendered run reproducible, but a rerun may differ.
- Proxies can survive blinding: employer names, wording and career breaks can correlate with protected characteristics. Semantic similarity is capped at a 20% baseline weight.
- English-centric parsing and taxonomy. Non-English resumes are flagged, not parsed well.
- Synthetic-only evaluation so far.

## Human oversight
- Requirements suggested by the AI must be confirmed by a person before they are used.
- Blind review mode is available, and hiring managers always see blinded results.
- Feedback is stored separately from scores.
- Every view, run and edit is written to the hash-chained audit log.
