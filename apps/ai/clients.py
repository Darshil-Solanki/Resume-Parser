"""LLM provider abstraction (ADR-0003).

``get_llm()`` returns the configured client. Every call goes through ``structured()``, which
enforces quota, caches by input hash, records usage and validates output against a Pydantic
schema. Providers are swappable via ``LLM_PROVIDER`` (gemini | none | fake).
"""

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol, TypeVar

import structlog
from django.conf import settings
from django.core.cache import cache
from pydantic import BaseModel, ValidationError

from apps.ai.models import LLMResponseCache, LLMUsage
from apps.core.cache import CACHE_ERRORS

log = structlog.get_logger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMUnavailableError(Exception):
    """No usable LLM right now (disabled, quota exhausted, provider down). Callers fall back."""

    def __init__(self, reason: str, retry_after: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


@dataclass
class RawResponse:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0


class Provider(Protocol):
    model: str

    def generate(self, *, system: str, prompt: str, schema: type[BaseModel]) -> RawResponse: ...


class GeminiProvider:
    def __init__(self, api_key: str, model: str) -> None:
        from google import genai

        self.model = model
        self._client = genai.Client(api_key=api_key)

    def generate(self, *, system: str, prompt: str, schema: type[BaseModel]) -> RawResponse:
        from google.genai import errors, types

        try:
            resp = self._client.models.generate_content(
                model=self.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    temperature=0,
                    response_mime_type="application/json",
                    response_schema=schema,
                ),
            )
        except errors.APIError as exc:
            if exc.code == 429:
                raise LLMUnavailableError("rate_limited", retry_after=60) from exc
            raise LLMUnavailableError(f"provider_error_{exc.code}") from exc
        except Exception as exc:  # network etc.
            raise LLMUnavailableError(f"provider_error: {type(exc).__name__}") from exc
        usage = resp.usage_metadata
        return RawResponse(
            text=resp.text or "",
            tokens_in=int(getattr(usage, "prompt_token_count", 0) or 0),
            tokens_out=int(getattr(usage, "candidates_token_count", 0) or 0),
        )


@dataclass
class FakeProvider:
    """Test double: returns queued JSON responses (or raises queued exceptions)."""

    model: str = "fake-model"
    responses: list[Any] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    # Used when the queue is empty: callable(prompt, schema) -> dict | str, or None to fail.
    default: Any = None

    def generate(self, *, system: str, prompt: str, schema: type[BaseModel]) -> RawResponse:
        self.calls.append({"system": system, "prompt": prompt, "schema": schema.__name__})
        if self.responses:
            item = self.responses.pop(0)
        elif self.default is not None:
            item = lambda p: self.default(p, schema)  # noqa: E731
        else:
            raise LLMUnavailableError("fake_exhausted")
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(prompt)
        text = item if isinstance(item, str) else json.dumps(item)
        return RawResponse(text=text, tokens_in=len(prompt) // 4, tokens_out=len(text) // 4)


# --- quota -------------------------------------------------------------------------------------


def _incr(key: str, ttl: int) -> int:
    cache.add(key, 0, timeout=ttl)
    try:
        return int(cache.incr(key))
    except ValueError:  # expired between add and incr
        cache.set(key, 1, timeout=ttl)
        return 1


def _count(key: str) -> int:
    try:
        return int(cache.get(key) or 0)
    except CACHE_ERRORS:  # quota store down: report nothing left (fail closed)
        return 10**9


def quota_remaining(org_id: Any = None) -> int:
    today = date.today().isoformat()
    left = settings.LLM_GLOBAL_RPD - _count(f"llm:rpd:{today}")
    if org_id is not None:
        left = min(left, settings.LLM_ORG_DAILY_LIMIT - _count(f"llm:org:{org_id}:{today}"))
    return max(left, 0)


def _acquire(org_id: Any) -> None:
    """Fixed-window counters (per minute, per day, per org per day). Atomic on Redis."""
    now = datetime.now()
    minute, today = now.strftime("%Y%m%d%H%M"), now.date().isoformat()
    if quota_remaining(org_id) <= 0:
        raise LLMUnavailableError("quota_exhausted", retry_after=_seconds_to_midnight(now))
    try:
        if _incr(f"llm:rpm:{minute}", 70) > settings.LLM_GLOBAL_RPM:
            raise LLMUnavailableError("rate_limited", retry_after=60 - now.second)
        _incr(f"llm:rpd:{today}", 90000)
        if org_id is not None:
            _incr(f"llm:org:{org_id}:{today}", 90000)
    except CACHE_ERRORS as exc:  # cannot count calls: do not call (rules/baseline fallback)
        raise LLMUnavailableError("quota_store_unavailable", retry_after=60) from exc


def _seconds_to_midnight(now: datetime) -> int:
    return (24 - now.hour) * 3600 - now.minute * 60 - now.second


# --- client --------------------------------------------------------------------------------------


class LLMClient:
    def __init__(self, provider: Provider | None) -> None:
        self.provider = provider

    @property
    def enabled(self) -> bool:
        return self.provider is not None

    @property
    def model(self) -> str:
        return self.provider.model if self.provider else "none"

    def structured(
        self,
        *,
        feature: str,
        prompt_version: str,
        system: str,
        prompt: str,
        schema: type[T],
        org_id: Any = None,
        use_cache: bool = True,
    ) -> T:
        if self.provider is None:
            raise LLMUnavailableError("disabled")
        key = hashlib.sha256(
            f"{feature}|{prompt_version}|{self.model}|{system}|{prompt}".encode()
        ).hexdigest()
        if use_cache:
            hit = LLMResponseCache.objects.filter(key=key).first()
            if hit is not None:
                self._usage(org_id, feature, LLMUsage.Outcome.CACHE_HIT)
                return schema.model_validate(hit.payload)
        try:
            _acquire(org_id)
        except LLMUnavailableError as exc:
            self._usage(
                org_id,
                feature,
                exc.reason
                if exc.reason in LLMUsage.Outcome.values
                else LLMUsage.Outcome.RATE_LIMITED,
            )
            raise
        started = time.monotonic()
        try:
            raw = self.provider.generate(system=system, prompt=prompt, schema=schema)
        except LLMUnavailableError:
            self._usage(org_id, feature, LLMUsage.Outcome.ERROR, started=started)
            raise
        try:
            parsed = schema.model_validate_json(raw.text)
        except ValidationError as exc:
            self._usage(org_id, feature, LLMUsage.Outcome.INVALID_OUTPUT, raw, started)
            raise LLMUnavailableError("invalid_output") from exc
        self._usage(org_id, feature, LLMUsage.Outcome.OK, raw, started)
        if use_cache:
            LLMResponseCache.objects.update_or_create(
                key=key,
                defaults={
                    "feature": feature,
                    "model": self.model,
                    "payload": parsed.model_dump(mode="json"),
                },
            )
        return parsed

    def _usage(
        self,
        org_id: Any,
        feature: str,
        outcome: str,
        raw: RawResponse | None = None,
        started: float | None = None,
    ) -> None:
        LLMUsage.objects.create(
            org_id=org_id,
            feature=feature,
            model=self.model,
            outcome=outcome,
            tokens_in=raw.tokens_in if raw else 0,
            tokens_out=raw.tokens_out if raw else 0,
            latency_ms=int((time.monotonic() - started) * 1000) if started else 0,
        )


_fake_provider: FakeProvider | None = None


def fake_provider() -> FakeProvider:
    """The shared FakeProvider used when LLM_PROVIDER=fake (tests)."""
    global _fake_provider
    if _fake_provider is None:
        _fake_provider = FakeProvider()
    return _fake_provider


def reset_fake_provider() -> FakeProvider:
    global _fake_provider
    _fake_provider = FakeProvider()
    return _fake_provider


def get_llm(org: Any = None) -> LLMClient:
    if org is not None and not org.setting("llm_enabled"):
        return LLMClient(None)
    provider = settings.LLM_PROVIDER
    if provider == "fake":
        return LLMClient(fake_provider())
    if provider == "gemini" and settings.GEMINI_API_KEY:
        return LLMClient(GeminiProvider(settings.GEMINI_API_KEY, settings.GEMINI_MODEL))
    return LLMClient(None)
