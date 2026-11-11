"""Base settings shared by every environment. Environment-specific files override these."""

from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
]
THIRD_PARTY_APPS = [
    "django_htmx",
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "axes",
    "csp",
    "django_celery_beat",
]
LOCAL_APPS = [
    "apps.core",
    "apps.accounts",
    "apps.compliance",
    "apps.documents",
    "apps.ingestion",
    "apps.parsing",
    "apps.taxonomy",
    "apps.candidates",
    "apps.ai",
    "apps.search",
    "apps.jobs",
    "apps.matching",
    "apps.integrations",
    "apps.web",
]
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "apps.core.middleware.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "csp.middleware.CSPMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "apps.accounts.middleware.ActiveOrganizationMiddleware",
    "apps.core.rls.RowLevelSecurityMiddleware",
    "apps.accounts.middleware.EnforceMfaMiddleware",
    "apps.accounts.middleware.SessionIdleTimeoutMiddleware",
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.accounts.context_processors.active_organization",
            ],
        },
    },
]

# SQLite by default (local development and small single-host installs). Set DATABASE_URL to a
# postgres:// URL to use PostgreSQL, which adds Row-Level Security, tsvector search and GIN
# indexes (ADR-0007). The recommended production setup is PostgreSQL.
SQLITE_PATH = env("SQLITE_PATH", default=str(BASE_DIR / "db.sqlite3"))
DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{SQLITE_PATH}")}
DATABASES["default"]["ATOMIC_REQUESTS"] = False
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"]["OPTIONS"] = {
        # Web, Celery workers and beat share one file: WAL lets readers run during a write,
        # IMMEDIATE serialises writers up front instead of failing mid-transaction.
        "timeout": 30,
        "transaction_mode": "IMMEDIATE",
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
    }
else:
    DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": env("CACHE_URL", default=REDIS_URL),
    }
}

AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "web:dashboard"

# --- allauth -----------------------------------------------------------------
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_EMAIL_VERIFICATION = env("ACCOUNT_EMAIL_VERIFICATION", default="mandatory")
ACCOUNT_SESSION_REMEMBER = False
ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE = True
ACCOUNT_RATE_LIMITS = {
    "login_failed": "10/m/ip,5/5m/key",
    "signup": "20/m/ip",
    "reset_password": "20/m/ip,5/m/key",  # nosec B105 - rate limit, not a secret
}
ACCOUNT_ALLOW_REGISTRATION = env.bool("ACCOUNT_ALLOW_REGISTRATION", default=True)
# A password-reset request for an unknown address sends nothing (the page looks the same, so
# it does not reveal which addresses have accounts).
ACCOUNT_EMAIL_UNKNOWN_ACCOUNTS = False
ACCOUNT_ADAPTER = "apps.accounts.adapters.AccountAdapter"
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = "Resume Intelligence"

# --- Client IP behind a reverse proxy ---------------------------------------------------------
# Number of proxies that append to X-Forwarded-For (nginx in production = 1). Used by the
# audit log, allauth's login rate limits, and axes. 0 = use REMOTE_ADDR.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)
ALLAUTH_TRUSTED_PROXY_COUNT = TRUSTED_PROXY_COUNT

# --- django-axes (brute-force lockout) ------------------------------------------
AXES_FAILURE_LIMIT = 10
AXES_COOLOFF_TIME = 1  # hours
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_TEMPLATE = "account/lockout.html"  # says how long to wait
AXES_IPWARE_PROXY_COUNT = TRUSTED_PROXY_COUNT or None
AXES_IPWARE_META_PRECEDENCE_ORDER = (
    ["HTTP_X_FORWARDED_FOR", "REMOTE_ADDR"] if TRUSTED_PROXY_COUNT else ["REMOTE_ADDR"]
)

# --- Sessions & security ---------------------------------------------------------
SESSION_COOKIE_AGE = 8 * 60 * 60  # absolute: 8h
SESSION_IDLE_TIMEOUT_SECONDS = env.int("SESSION_IDLE_TIMEOUT_SECONDS", default=60 * 60)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Strict CSP: no inline scripts or eval; HTMX and the small app scripts are self-hosted.
CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": ["'self'"],
        "script-src": ["'self'"],
        "style-src": ["'self'"],
        "img-src": ["'self'", "data:"],
        "font-src": ["'self'"],
        "connect-src": ["'self'"],
        "frame-ancestors": ["'none'"],
        "form-action": ["'self'"],
        "base-uri": ["'self'"],
        "object-src": ["'none'"],
    }
}

# --- i18n / static ---------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = env("STATIC_ROOT", default=str(BASE_DIR / "staticfiles"))
STATICFILES_DIRS = [BASE_DIR / "static"]

# --- Celery ----------------------------------------------------------------------------
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=REDIS_URL)
CELERY_RESULT_BACKEND = None
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 3600}
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)

# --- Email -------------------------------------------------------------------------------
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@resume-intel.local")

# --- Audit -----------------------------------------------------------------------------------
# Secret mixed into the audit hash chain so an attacker with DB write access cannot
# silently recompute the chain after tampering.
AUDIT_HASH_KEY = env("AUDIT_HASH_KEY", default=SECRET_KEY)

# --- Logging (structlog) ----------------------------------------------------------------------
# By default every process appends JSON lines to LOG_DIR/LOG_FILE (one file per process type:
# the systemd units set LOG_FILE=web.jsonl / worker.jsonl). LOG_CONSOLE also writes to stderr
# (human-readable when LOG_JSON=false).
LOG_LEVEL = env("LOG_LEVEL", default="INFO")
LOG_DIR = env("LOG_DIR", default=str(BASE_DIR / "logs"))
LOG_FILE = env("LOG_FILE", default="app.jsonl")
LOG_JSON = env.bool("LOG_JSON", default=True)
LOG_CONSOLE = env.bool("LOG_CONSOLE", default=False)

from apps.core.logging import build_logging_config  # noqa: E402

LOGGING = build_logging_config(
    level=LOG_LEVEL, json=LOG_JSON, log_dir=LOG_DIR, log_file=LOG_FILE, console=LOG_CONSOLE
)
# Celery must not replace this configuration with its own handlers.
CELERY_WORKER_HIJACK_ROOT_LOGGER = False

# Non-default admin path to cut automated scanning noise (not a security control).
ADMIN_URL = env("DJANGO_ADMIN_URL", default="admin/")

# --- Documents & storage (ADR-0005) ------------------------------------------------------
# Encrypted blobs live on a local/volume filesystem by default; set DOCUMENT_STORAGE=s3 to use
# an S3-compatible bucket (Backblaze B2, Cloudflare R2, AWS S3).
DOCUMENTS_ROOT = env("DOCUMENTS_ROOT", default=str(BASE_DIR / "media" / "documents"))
_document_storage = (
    {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": env("S3_BUCKET", default=""),
            "endpoint_url": env("S3_ENDPOINT_URL", default=None),
            "access_key": env("S3_ACCESS_KEY_ID", default=""),
            "secret_key": env("S3_SECRET_ACCESS_KEY", default=""),
            "default_acl": "private",
            "file_overwrite": False,
        },
    }
    if env("DOCUMENT_STORAGE", default="filesystem") == "s3"
    else {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": DOCUMENTS_ROOT, "base_url": None},
    }
)
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "documents": _document_storage,
}
DOCUMENT_KEKS = env("DOCUMENT_KEKS")
DOCUMENT_ACTIVE_KEK = env("DOCUMENT_ACTIVE_KEK", default="k1")
BLIND_INDEX_KEY = env("BLIND_INDEX_KEY")

UPLOAD_MAX_FILES = env.int("UPLOAD_MAX_FILES", default=20)
UPLOAD_MAX_BYTES = env.int("UPLOAD_MAX_BYTES", default=10 * 1024 * 1024)
UPLOAD_MAX_PENDING_PER_ORG = env.int("UPLOAD_MAX_PENDING_PER_ORG", default=500)
PDF_MAX_PAGES = env.int("PDF_MAX_PAGES", default=20)
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

# Malware scanning: ClamAV clamd over TCP. Empty host = scanning skipped (recorded per document).
CLAMD_HOST = env("CLAMD_HOST", default="")
CLAMD_PORT = env.int("CLAMD_PORT", default=3310)
LIBREOFFICE_BINARY = env("LIBREOFFICE_BINARY", default="soffice")
OCR_ENABLED = env.bool("OCR_ENABLED", default=True)  # used only if ocrmypdf is installed
OCR_LANGUAGES = env("OCR_LANGUAGES", default="eng")
EXTRACTION_TIMEOUT_SECONDS = env.int("EXTRACTION_TIMEOUT_SECONDS", default=60)
PIPELINE_VERSION = "1"
STUCK_DOCUMENT_MINUTES = env.int("STUCK_DOCUMENT_MINUTES", default=30)

CELERY_TASK_ROUTES = {
    "ingestion.validate": {"queue": "ingest"},
    "ingestion.extract": {"queue": "extract"},
    "ingestion.parse": {"queue": "parse_llm"},
    "ingestion.index": {"queue": "index"},
    "ingestion.*": {"queue": "default"},
    "search.*": {"queue": "embed"},
    "matching.*": {"queue": "parse_llm"},
    "compliance.*": {"queue": "maintenance"},
}
CELERY_BEAT_SCHEDULE = {
    "reap-stuck-documents": {"task": "ingestion.reap_stuck", "schedule": 300.0},
}

# --- AI (ADR-0003). Free-tier data may be used by Google: synthetic/consented data only. -------
LLM_PROVIDER = env("LLM_PROVIDER", default="gemini")  # gemini | none | fake (tests)
GEMINI_API_KEY = env("GEMINI_API_KEY", default="")
GEMINI_MODEL = env("GEMINI_MODEL", default="gemini-2.5-flash")
# Stay below the published free-tier limits (they change; check the Gemini docs).
LLM_GLOBAL_RPM = env.int("LLM_GLOBAL_RPM", default=8)
LLM_GLOBAL_RPD = env.int("LLM_GLOBAL_RPD", default=200)
LLM_ORG_DAILY_LIMIT = env.int("LLM_ORG_DAILY_LIMIT", default=150)
LLM_MAX_INPUT_CHARS = env.int("LLM_MAX_INPUT_CHARS", default=24000)
LLM_BACKFILL_RESERVE = env.int("LLM_BACKFILL_RESERVE", default=30)
CELERY_BEAT_SCHEDULE["llm-backfill"] = {"task": "ingestion.llm_backfill", "schedule": 900.0}

# --- Search (ADR-0002) ---------------------------------------------------------------------------
# Vector index: "sqlite" (default) stores chunk vectors in the main database and searches
# them exactly with numpy (no extra service). "qdrant" uses a Qdrant server at QDRANT_URL.
VECTOR_BACKEND = env("VECTOR_BACKEND", default="sqlite")
QDRANT_URL = env("QDRANT_URL", default="http://localhost:6333")  # ":memory:" for tests
QDRANT_API_KEY = env("QDRANT_API_KEY", default=None)
QDRANT_COLLECTION_ALIAS = "candidate_chunks"
EMBEDDER = env("EMBEDDER", default="fastembed")  # fastembed | hash (tests)
EMBEDDING_MODEL = env("EMBEDDING_MODEL", default="BAAI/bge-small-en-v1.5")
EMBEDDING_DIM = 384
FASTEMBED_CACHE_PATH = env("FASTEMBED_CACHE_PATH", default=str(BASE_DIR / ".devdata" / "models"))
SEARCH_LEG_LIMIT = 200
RRF_K = 60
CELERY_BEAT_SCHEDULE["outbox-relay"] = {"task": "search.relay_outbox", "schedule": 10.0}

# --- Matching (ADR-0006) -------------------------------------------------------------------
MATCH_AI_SHORTLIST = env.int("MATCH_AI_SHORTLIST", default=30)
MATCH_QUOTA_RESERVE = env.int("MATCH_QUOTA_RESERVE", default=20)  # keep quota for parsing
CELERY_BEAT_SCHEDULE["match-resume-pending"] = {
    "task": "matching.resume_pending",
    "schedule": 3600.0,
}

# --- Email forwarding ----------------------------------------------------------------
INBOUND_EMAIL_DOMAIN = env("INBOUND_EMAIL_DOMAIN", default="in.resume-intel.local")
INBOUND_WEBHOOK_SECRET = env("INBOUND_WEBHOOK_SECRET", default="")
INBOUND_MAX_BODY_BYTES = 30 * 1024 * 1024
CELERY_BEAT_SCHEDULE["purge-inbound-raw"] = {
    "task": "compliance.purge_inbound_raw",
    "schedule": 3600.0,
}

from celery.schedules import crontab  # noqa: E402

CELERY_BEAT_SCHEDULE["retention-nightly"] = {
    "task": "compliance.retention",
    "schedule": crontab(hour=2, minute=15),
}

# --- Observability (all optional) -----------------------------------------------------------
# Prometheus scrape endpoint /metrics: off unless METRICS_ENABLED=true (Grafana/Prometheus are
# not required to run the app). Sentry: only when SENTRY_DSN is set.
METRICS_ENABLED = env.bool("METRICS_ENABLED", default=False)
METRICS_TOKEN = env("METRICS_TOKEN", default="")
SENTRY_DSN = env("SENTRY_DSN", default="")
# Cross-encoder re-ranking of the top hybrid results (loads a ~90 MB model in the web process).
SEARCH_RERANK_ENABLED = env.bool("SEARCH_RERANK_ENABLED", default=True)
SEARCH_RERANK_TOP_K = env.int("SEARCH_RERANK_TOP_K", default=50)
RERANK_MODEL = env("RERANK_MODEL", default="Xenova/ms-marco-MiniLM-L-6-v2")

# --- Gmail OAuth (Google "Testing" mode) -------------------------------------------
GOOGLE_OAUTH_CLIENT_ID = env("GOOGLE_OAUTH_CLIENT_ID", default="")
GOOGLE_OAUTH_CLIENT_SECRET = env("GOOGLE_OAUTH_CLIENT_SECRET", default="")
GOOGLE_OAUTH_REDIRECT_URI = env(
    "GOOGLE_OAUTH_REDIRECT_URI", default="http://localhost:8000/integrations/gmail/callback/"
)
CELERY_BEAT_SCHEDULE["gmail-sync"] = {"task": "ingestion.gmail_sync", "schedule": 300.0}
