"""structlog configuration with a PII-scrubbing processor.

Imported from settings, so this module must not import Django models.
"""

import logging
import re
from pathlib import Path
from typing import Any

import structlog

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")
# Keys whose values must never reach logs (resume text, tokens, secrets).
_REDACT_KEYS = {
    "password",
    "token",
    "secret",
    "authorization",
    "cookie",
    "text",
    "resume_text",
    "raw",
    "body",
    "refresh_token",
}


_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}(:\d+)?$")


def _phone_or_ip(m: re.Match[str]) -> str:
    return (
        m.group(0)
        if _IPV4_RE.match(m.group(0))
        or ("." in m.group(0).strip(".") and m.group(0).count(".") >= 3)
        else "[phone]"
    )


_UUID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)


def scrub_value(value: Any) -> Any:
    if isinstance(value, str) and _UUID_RE.match(value):
        return value
    if isinstance(value, str):
        value = _EMAIL_RE.sub("[email]", value)
        return _PHONE_RE.sub(_phone_or_ip, value)
    if isinstance(value, dict):
        return {k: scrub_pair(k, v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(scrub_value(v) for v in value)
    return value


def scrub_pair(key: str, value: Any) -> Any:
    if key.lower() in _REDACT_KEYS:
        return "[redacted]"
    if key.endswith("_id") and isinstance(value, str) and len(value) <= 64:
        return value
    return scrub_value(value)


def scrub_pii(_logger: Any, _method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    return {k: scrub_pair(k, v) for k, v in event_dict.items()}


_SHARED_PROCESSORS: list[Any] = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
    structlog.processors.StackInfoRenderer(),
    structlog.processors.format_exc_info,
    scrub_pii,
]


def build_logging_config(
    level: str = "INFO",
    json: bool = True,
    *,
    log_dir: str | None = None,
    log_file: str = "app.jsonl",
    console: bool = True,
) -> dict[str, Any]:
    """Logging for every process (web, Celery worker/beat, management commands).

    * ``log_dir`` set: one JSON object per line (JSONL) appended to ``<log_dir>/<log_file>``.
      ``WatchedFileHandler`` reopens the file after logrotate moves it, and several processes
      can append to the same file.
    * ``console``: also log to stderr, as JSON or as a human-readable line (``json=False``).
    """
    console_renderer = (
        structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[*_SHARED_PROCESSORS, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    def _formatter(renderer: Any) -> dict[str, Any]:
        return {
            "()": structlog.stdlib.ProcessorFormatter,
            "processors": [structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
            "foreign_pre_chain": _SHARED_PROCESSORS,
        }

    handlers: dict[str, Any] = {}
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        handlers["file"] = {
            "class": "logging.handlers.WatchedFileHandler",
            "filename": str(Path(log_dir) / log_file),
            "encoding": "utf-8",
            "formatter": "jsonl",
        }
    if console or not handlers:
        handlers["console"] = {"class": "logging.StreamHandler", "formatter": "console"}
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "jsonl": _formatter(structlog.processors.JSONRenderer()),
            "console": _formatter(console_renderer),
        },
        "handlers": handlers,
        "root": {"handlers": list(handlers), "level": level},
        "loggers": {
            "django.db.backends": {"level": "WARNING"},
            "httpx": {"level": "WARNING"},
            "httpcore": {"level": "WARNING"},
            # Request bodies can contain resumes; never log them.
            "django.request": {"level": "ERROR"},
        },
    }


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)


logging.captureWarnings(True)
