from .base import *

DEBUG = env.bool("DJANGO_DEBUG", default=True)
ACCOUNT_EMAIL_VERIFICATION = env("ACCOUNT_EMAIL_VERIFICATION", default="optional")
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
# Local development: JSONL file in LOG_DIR as everywhere, plus readable console output.
LOGGING = build_logging_config(
    level=LOG_LEVEL,
    json=env.bool("LOG_JSON", default=False),
    log_dir=LOG_DIR,
    log_file=LOG_FILE,
    console=env.bool("LOG_CONSOLE", default=True),
)
WHITENOISE_AUTOREFRESH = True
