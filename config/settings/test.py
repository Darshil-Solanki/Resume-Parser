import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("DOCUMENT_KEKS", "k1:" + "A" * 43)
os.environ.setdefault("BLIND_INDEX_KEY", "test-blind-index-key")

from .base import *

DEBUG = False
# Tests use in-memory SQLite unless TEST_DATABASE_URL points at Postgres (CI runs both).
DATABASES = {"default": env.db("TEST_DATABASE_URL", default="sqlite://:memory:")}
DATABASES["default"]["ATOMIC_REQUESTS"] = False
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    DATABASES["default"]["OPTIONS"] = {"transaction_mode": "IMMEDIATE"}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_RATE_LIMITS = False  # type: ignore[assignment]
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
AXES_ENABLED = False
AUDIT_HASH_KEY = "test-audit-key"
LOGGING = build_logging_config(level="WARNING", json=False, log_dir=None, console=True)
INSTALLED_APPS = [*INSTALLED_APPS, "tests.tenancy"]
WHITENOISE_AUTOREFRESH = True  # serve from finders; no collectstatic needed in tests
import tempfile  # noqa: E402

DOCUMENTS_ROOT = tempfile.mkdtemp(prefix="ri-test-docs-")
STORAGES = {
    **STORAGES,
    "documents": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": DOCUMENTS_ROOT},
    },
}
CLAMD_HOST = ""
LLM_PROVIDER = "fake"
LLM_GLOBAL_RPM = 1000
LLM_GLOBAL_RPD = 10000
LLM_ORG_DAILY_LIMIT = 10000
QDRANT_URL = ":memory:"
VECTOR_BACKEND = "qdrant"  # the sqlite backend has its own tests (override per test)
EMBEDDER = "hash"
MATCH_QUOTA_RESERVE = 0
INBOUND_WEBHOOK_SECRET = "test-webhook-secret"  # nosec B105 - test only
INBOUND_EMAIL_DOMAIN = "in.example.test"
GOOGLE_OAUTH_CLIENT_ID = "test-client"
GOOGLE_OAUTH_CLIENT_SECRET = "test-secret"  # nosec B105 - test only
METRICS_ENABLED = True
