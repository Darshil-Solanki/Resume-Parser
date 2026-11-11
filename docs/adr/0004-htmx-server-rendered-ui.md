# ADR-0004: Server-rendered UI with Django templates + HTMX

- Status: Accepted

## Decision
- The UI is Django templates with HTMX 2 for partial updates (live document status, run progress, filters, audit paging). Small behaviours (evidence highlighting, inline edit toggles, round theme button, mobile menu) are plain JavaScript modules in `static/js/`. Tailwind is compiled by the standalone CLI.
- All JS is self-hosted under `static/` with pinned versions, so a strict CSP (`script-src 'self'`, no inline script, no eval) holds.
- HTMX is configured with `selfRequestsOnly`, `allowEval=false` and `allowScriptTags=false`.
- The evidence viewer shows the extracted text of each source document and highlights the character range a field was parsed from (text nodes only, never `innerHTML`).
- Colour theme: system (default), light or dark, stored per browser; the dark theme remaps the colour palette in CSS so templates need no per-element dark classes.

## Consequences
- One codebase and little JS.
- Rich interactions need deliberate small JS modules.
