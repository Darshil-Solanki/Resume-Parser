# ADR-0005: Envelope encryption for files, column encryption for contact PII, plaintext FTS text

- Status: Accepted

## Decision
- **Files:** each document is encrypted with AES-256-GCM using a random per-file DEK. The DEK is wrapped by a KEK from the environment (`DOCUMENT_KEKS` in the mode-0600 `.env`, never committed), and the `key_id` is stored for rotation. Destroying the DEK on erasure crypto-shreds the file.
- **Contact PII (email, phone):** stored as AES-GCM ciphertext plus an HMAC blind index for exact-match dedupe and lookups.
- **Resume text:** stays plaintext in the database (Postgres or SQLite) so full-text search works. It is protected by file permissions, disk encryption where available, network isolation and encrypted backups.
- **Audit log:** append-only (DB trigger) and HMAC hash-chained with `AUDIT_HASH_KEY`.

## Consequences
- An attacker who dumps the database reads resume text but not contact details or files without the KEK. This is a documented, accepted trade-off for search quality.
