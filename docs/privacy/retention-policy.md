# Data retention policy

| Data | Retention | Mechanism |
|---|---|---|
| Candidate profile, documents, vectors | `retention_days` (org setting, default 180) after the last activity | Nightly `compliance.retention` task: warns admins 14 days ahead, then erases everywhere (`erase_candidate`) |
| Raw inbound email (MIME) | 7 days | Hourly `compliance.purge_inbound_raw` task |
| LLM response cache | Holds no direct PII (redacted input). Purge alongside retention as needed | `ai_llmresponsecache` |
| Audit events | 2 years (identifiers only, no resume content) | Partition drop (planned when volume needs it) |
| Suppression hashes | Indefinite (they only block re-ingestion of people who objected) | `compliance_suppressionentry` |
| Backups | 14 days | nightly cron job deletes backup files older than 14 days (`docs/runbooks/restore.md`) |

"Activity" means a new resume or a human edit. Retention-driven erasure does **not** add a suppression entry (the person may re-apply). An erasure request or consent withdrawal does.
