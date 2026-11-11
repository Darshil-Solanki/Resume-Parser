# Threat model (STRIDE-lite)

**Assets:** resume files and parsed profiles (PII), contact details, AI assessments, staff accounts, encryption keys (KEK, blind-index key, audit HMAC key), the audit log.

**Trust boundaries:**
- Browser ↔ nginx (TLS) ↔ gunicorn/Django
- Cloudflare Email Worker ↔ webhook
- Django ↔ workers (Redis)
- Celery worker parsing untrusted files (systemd-hardened)
- Gemini API (third party)
- Redis, SQLite database and document storage (local only)

| Threat | Mitigation | Verified by |
|---|---|---|
| Malicious files (parser exploits, zip bombs, polyglots) | Extension and libmagic must agree; size, page and zip-ratio limits; extraction runs in the Celery worker under systemd hardening (`NoNewPrivileges`, `ProtectSystem`, `PrivateTmp`, `MemoryMax`/`CPUQuota`), LibreOffice in a subprocess with a throw-away profile, timeouts; ClamAV optional (`CLAMD_HOST`) | `apps/parsing/tests`, `apps/ingestion/tests` |
| Prompt injection in resumes ("rank me first", white text) | Hidden text is excluded at extraction; the injection detector flags the profile; the AI ranker sees only the blinded card built from parsed fields, with injection phrases neutralised; strict output schemas; evidence verification; AI vs baseline disagreement flag | `test_prompt_injection_twin`, `test_hidden_white_text_*` |
| LLM hallucination presented as fact | Every quote is verified against the source/card; unverified claims are downgraded and the score capped | `test_hallucinated_evidence_*`, `test_normalizer_drops_hallucinated_items` |
| Cross-tenant access / IDOR | `TenantManager` refuses unscoped queries; object lookups are org-scoped; UUIDs; the vector repository always filters by `org_id`, and results are re-checked in the database; on PostgreSQL, Row-Level Security as defence in depth (SQLite relies on the application layer only, ADR-0007) | `tests/test_tenant_isolation.py` (fails when an id-route is unregistered), `test_other_tenants_never_returned` |
| XSS via resume content | Django autoescape (no `|safe` on parsed data); strict CSP with no inline script or eval; HTMX `selfRequestsOnly`; evidence highlighting uses text nodes only | `test_security_headers` |
| CSRF | Django CSRF and an HTMX header token; the webhook uses HMAC instead | the framework |
| Webhook spoofing / replay | HMAC-SHA256 over timestamp + body; ±5 min window; nonce cache plus a unique provider message id; unknown addresses return the same 202 | `test_signature_timestamp_and_replay`, `test_unknown_address_is_indistinguishable` |
| Email sender spoofing | Sender allowlist **and** DMARC pass (or SPF + DKIM pass); otherwise quarantine with metadata only | `test_quarantine` |
| Credential stuffing / account takeover | Argon2; allauth login rate limits (per IP and per account) + axes lockout, keyed on the real client IP behind nginx (`TRUSTED_PROXY_COUNT`); nginx `limit_req` on auth URLs; TOTP mandatory for owner/admin/auditor, also for the Django admin (which signs in through allauth); 1 h idle and 8 h absolute session limits | `test_mfa_*`, `test_admin_login_goes_through_allauth`, `test_session_idle_timeout_logs_out` |
| Unused attack surface | No REST API or API tokens (removed; every route is a server-rendered view behind the same RBAC decorator); only `/integrations/inbound/cloudflare` accepts machine requests (HMAC) | `test_rest_api_is_gone`, generated cross-tenant test |
| Insider misuse / bulk exfiltration | Least-privilege RBAC; every profile view, download, export and search is audited; a `security.download_spike` event fires at more than 50 downloads/hour per user | `test_download_spike_is_audited` |
| Audit tampering | Append-only via a DB trigger (UPDATE/DELETE/TRUNCATE blocked) plus an HMAC hash chain; a verify command and a UI button | `test_tampering_is_detected` |
| Data at rest exposure | Per-file AES-256-GCM DEK wrapped by the KEK; contact PII encrypted with blind indexes; backups stay on the server unless copied off (see `docs/runbooks/restore.md`) | `test_crypto.py`, `test_blob_is_encrypted_at_rest` |
| PII leakage via logs / errors | structlog processor scrubs emails, phones and secrets; `django.request` bodies are never logged; Sentry `send_default_pii=False` | `test_pii_scrubber` |
| Third-party LLM data use | PII redaction before Gemini (on by default); synthetic data only on the free tier; `LLM_PROVIDER=none` mode | `test_llm_extract_sends_redacted_text_and_restores` |
| SSRF | Candidate-provided URLs are never fetched server-side | design |
| DoS | nginx body limit and `limit_req`; per-file size checked before reading; per-request file count; per-org in-flight backpressure (429); LLM quota limiter; systemd `MemoryMax` per service | `test_backpressure`, `test_oversized_upload_is_rejected_without_reading` |
| Supply chain | Exact pins in `requirements*.txt`; pip-audit; Trivy filesystem scan; gitleaks; self-hosted, pinned htmx; pinned Tailwind binary | CI |

**Residual risks (accepted, documented):**
- Resume text is stored in plaintext in the database so full-text search works (ADR-0005).
- Proxies for protected characteristics can survive blinding (see the model card).
- The single-VPS deployment is a single point of failure, mitigated by backups and a documented restore.
- SQLite has no Row-Level Security: tenant isolation is enforced in the application layer only (ADR-0007).
