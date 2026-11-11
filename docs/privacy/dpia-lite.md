# DPIA-lite (data protection impact assessment, portfolio edition)

> This is not legal advice or a compliance certification. Recruitment AI is "high-risk" under the EU AI Act, and NYC Local Law 144 requires bias audits. Get a legal review before real use.

| Item | Answer |
|---|---|
| Purpose | Help recruiting staff organise, search and prioritise applicant resumes. Assistive only. |
| Data subjects | Job candidates. They have no login; their rights are exercised through staff (Privacy → Data subject requests). |
| Data | Resume files; parsed contact details (encrypted), work history, education, skills; AI assessments; audit trail. Never extracted: age, DOB, gender, nationality, ethnicity, religion, marital status, health, photos. |
| Lawful basis | Recorded per document and per candidate (consent / candidate applied / legitimate interest / forwarded by recruiter). Uploaders attest to it; email forwarding cannot be enabled without an org default basis and a privacy notice URL. |
| Minimisation | Protected attributes are not extracted. The AI ranker receives blinded cards. Raw emails are deleted after 7 days. Hiring managers only see blinded results for jobs assigned to them. |
| Retention | Per-org setting (default 180 days after last activity). Admins are warned 14 days ahead; a nightly job then erases the data everywhere. Backups age out within 14 days. |
| Rights | Access: a zip export with the profile, processing history, AI assessments, audit trail and original files. Erasure: across the database (including its full-text index), file storage (key destroyed) and the vector index, verified and recorded; a suppression hash blocks re-ingestion. Rectification: in-app edits, logged and never overwritten by re-parsing. Consent withdrawal triggers erasure. |
| Processors | Gemini (Google). On the free tier, content may be used to improve Google's products, so use it only with synthetic or consented data, otherwise a paid tier/Vertex or `LLM_PROVIDER=none`. Cloudflare (email routing, optional). |
| Automated decision-making | None. Rankings are assistive; there is no auto-reject; feedback is recorded separately; disagreement and uncertainty flags push people to review. |
| Key risks → mitigations | Bias → blinding, counterfactual tests, model card, human review. Breach → encryption, RBAC, audit, MFA. Hallucination → evidence verification. Misuse of free-tier LLM → setting, warning and docs. |
