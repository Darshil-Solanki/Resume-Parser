# Resume Intelligence Platform

An AI-assisted resume intelligence platform. Recruiters ingest resumes (upload, a forwarding address, or a Gmail label) and review structured profiles where every field links to evidence in the resume. They can search candidates with hybrid keyword and semantic search, and get **AI-generated, evidence-verified rankings** against a job.

> **Assistive, not autonomous.** AI scores can be wrong or biased. Every claim is checked against the source, nothing is auto-rejected, and humans make every decision. See [`docs/responsible-ai/model-card.md`](docs/responsible-ai/model-card.md).

**Stack:**
- Django 5.2 · HTMX · Celery/Redis
- **SQLite by default**; **PostgreSQL** when `DATABASE_URL` is set (adds RLS, `tsvector` FTS and GIN indexes; [ADR-0007](docs/adr/0007-sqlite-default-postgres-optional.md))
- Semantic search over vectors stored in the database by default; Qdrant optional ([ADR-0008](docs/adr/0008-database-vector-backend.md))
- Gemini free tier (via a provider interface) + rule-based fallback · fastembed (local embeddings + cross-encoder)

## Quickstart (local)
You need Python ≥ 3.12, `libmagic`, `redis-server` and `curl`. LibreOffice is optional (it handles DOC/RTF/ODT).

**1. Create a virtualenv and install the dependencies:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-dev.txt     # or requirements.txt for runtime only
```

**2. Configure.** Copy the example and set the keys it lists. The database defaults to `./db.sqlite3`.
```bash
cp .env.example .env
```

**3. Start Redis** (Celery broker and cache):
```bash
redis-server --port 6379 --daemonize yes
```

**4. Build the CSS** (standalone Tailwind CLI, no Node):
```bash
mkdir -p bin
curl -fsSL -o bin/tailwindcss https://github.com/tailwindlabs/tailwindcss/releases/download/v4.1.11/tailwindcss-linux-x64
chmod +x bin/tailwindcss
./bin/tailwindcss -i assets/tailwind.css -o static/css/app.css --minify
```

**5. Create the database and run the app:**
```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver                     # http://127.0.0.1:8000
```

**6. Run the pipeline worker and scheduler** in a second terminal (with the venv activated):
```bash
celery -A config worker -B -Q default,ingest,extract,parse_llm,embed,index,maintenance -l info
```

**7. Optional: demo data** (fictional users, candidates, a job and sample resume files):
```bash
python manage.py setup_demo --password 'choose-a-long-password' --sample-dir demo-files
```

- **Logs:** JSON lines in `./logs/app.jsonl` (plus readable console output in development).
- **LLM:** set `GEMINI_API_KEY` in `.env` to enable it. Without a key everything runs in rules/baseline mode. **The free tier may use data to improve Google's products, so use only synthetic or consented resumes.**


## Quality gates (CI)
- 409 tests. CI runs them on both SQLite and PostgreSQL. They include:
  - a generated cross-tenant isolation test over every id-bearing route
  - RLS (Postgres), crypto, retries and the DLQ
  - prompt-injection and hallucination suites
  - counterfactual blinding tests
  - parsing eval gates
- ruff, mypy, import-linter contracts, `check --deploy`, bandit, pip-audit, gitleaks and Trivy (filesystem scan).
- To run them locally, see [Commands](#commands).

## Evaluation (synthetic data; see `evals/reports/`)

| Eval | Result |
|---|---|
| Parsing, rules (n=100) | skills F1 0.976, experiences F1 0.979, names/contacts/dates 100%, unverified evidence 0% |
| Search (n=200, real bge-small, SQLite FTS5 + database vectors) | nDCG@10: keyword 0.59 · semantic 0.88 · hybrid **0.94** · hybrid + rerank 0.953 (recall@50: keyword 0.18, hybrid 0.86). Identical with Qdrant and with PostgreSQL FTS |
| Latency (5k candidates, in-process, SQLite + database vectors) | keyword p50 1 / p95 30 ms · semantic 21 / 26 ms · hybrid **24 / 47 ms** (warm; the first query after a change reloads the org's vectors, ~0.3 s) |
| Ranking (n=120, 4 jobs) | AI ranker **not measured yet** (needs `GEMINI_API_KEY`). Baseline nDCG@10 1.0 on every job (saturated on synthetic data). Counterfactual identity swaps leave the AI's card byte-identical in 100% of samples |


## Commands
Run these from the project root with the virtualenv activated (`source .venv/bin/activate`).

**Tests and quality:**

| Task | Command |
|---|---|
| Tests (SQLite, in-memory) | `python -m pytest` |
| Tests against PostgreSQL | `TEST_DATABASE_URL=postgres://user:pass@127.0.0.1:5432/resume python -m pytest` |
| Coverage | `python -m pytest --cov --cov-report=term-missing` |
| Lint + format check | `ruff check . && ruff format --check .` |
| Auto-fix + format | `ruff check . --fix && ruff format .` |
| Type check | `mypy apps config` |
| Module boundaries | `lint-imports` |
| Migrations up to date | `python manage.py makemigrations --check --dry-run` |
| Deployment checklist | `DJANGO_SETTINGS_MODULE=config.settings.prod DJANGO_SECRET_KEY=$(python -c 'import secrets;print(secrets.token_urlsafe(50))') DJANGO_ALLOWED_HOSTS=example.com python manage.py check --deploy --fail-level WARNING` |
| Security scans | `bandit -q -c pyproject.toml -r apps config && pip-audit -r requirements.txt -l` |
| Everything CI runs | the lint, type check, module boundaries, migrations check, tests and deployment checklist rows above, in that order |
| Pre-commit hooks | `pre-commit install` |

**Development:**

| Task | Command |
|---|---|
| Rebuild CSS on change | `./bin/tailwindcss -i assets/tailwind.css -o static/css/app.css --watch` |
| Run without a worker (tasks inline) | set `CELERY_TASK_ALWAYS_EAGER=true` in `.env` |
| Separate scheduler | `celery -A config beat -l info` |
| Stop Redis | `redis-cli -p 6379 shutdown nosave` |
| Use Qdrant instead of database vectors | `curl -fsSL https://github.com/qdrant/qdrant/releases/download/v1.20.0/qdrant-x86_64-unknown-linux-gnu.tar.gz \| tar -xz -C bin && ./bin/qdrant &`, then set `VECTOR_BACKEND=qdrant` and run `python manage.py reindex_qdrant` |
| Reset the local SQLite database | `rm -f db.sqlite3 db.sqlite3-wal db.sqlite3-shm && python manage.py migrate` |

**Data, evals and operations:**

| Task | Command |
|---|---|
| Evals | `python manage.py eval_parsing --parser rules` · `python manage.py eval_search -n 200` · `python manage.py eval_ranking` (writes `evals/reports/`) |
| Demo data (users, candidates, job, sample files) | `python manage.py setup_demo --password '<long password>' --sample-dir demo-files` |
| Test email forwarding without Cloudflare | `python manage.py simulate_inbound_email --to <mailbox address> --from <allowed sender> <file>` |
| More synthetic candidates | `python manage.py seed_synthetic --org "Demo Recruiting" --candidates 500` |
| Rebuild the vector index | `python manage.py reindex_qdrant` (either backend) |
| Verify the audit chain | `python manage.py verify_audit_chain` |
| Re-wrap document keys after a KEK change | `python manage.py rotate_kek` |
