from typing import Any

from django import template

register = template.Library()

_BADGES = {
    "ready": "bg-green-100 text-green-800",
    "needs_review": "bg-amber-100 text-amber-800",
    "rejected": "bg-red-100 text-red-800",
    "failed": "bg-red-100 text-red-800",
    "done": "bg-green-100 text-green-800",
    "pending": "bg-slate-100 text-slate-700",
    "skipped": "bg-slate-100 text-slate-700",
}


@register.filter
def state_badge(state: str) -> str:
    return _BADGES.get(str(state), "bg-blue-100 text-blue-800")


@register.filter
def filesize(n: int) -> str:
    n = int(n or 0)
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024  # type: ignore[assignment]
    return f"{n:.1f} GB"


@register.filter
def get_item(d: dict, key: str):  # type: ignore[no-untyped-def]
    return d.get(key) if isinstance(d, dict) else None


@register.filter
def pct(value: float) -> int:
    return round(float(value or 0) * 100)


@register.filter
def years(months: int | None) -> str:
    """Months -> years with at most one decimal (18 -> "1.5", 24 -> "2")."""
    if not months:
        return ""
    value = round(months / 12, 1)
    return f"{value:g}"


# Plain-language labels for the machine reasons a profile is in the review queue.
_REVIEW_REASONS = {
    "hidden_text": "the file contains hidden (invisible) text, which was excluded",
    "prompt_injection_suspected": "the file contains instruction-like text aimed at AI tools",
    "end_before_start": "a job or study ends before it starts",
    "start_in_future": "a date is in the future",
    "unverified_items_dropped": (
        "some AI-extracted items had no evidence in the text and were dropped"
    ),
    "rules_only_parse": "parsed by rules only (no AI); check the details",
    "low_confidence": "the parser was not confident",
    "low_text_density": "very little text was found (possibly a scan)",
    "possible_duplicate": "this may be the same person as another profile",
    "linked_by_email": "linked to this profile by email address",
    "linked_by_phone": "linked to this profile by phone number",
    "linked_by_near_duplicate_text": "linked to this profile because the text is nearly identical",
}


@register.filter
def review_reason(code: str) -> str:
    return _REVIEW_REASONS.get(str(code), str(code).replace("_", " "))


_STAGE_BADGES = {
    "shortlisted": "bg-sky-100 text-sky-800",
    "interview": "bg-violet-100 text-violet-800",
    "offer": "bg-amber-100 text-amber-800",
    "hired": "bg-green-100 text-green-800",
    "rejected": "bg-slate-200 text-slate-700",
}


@register.filter
def stage_badge(stage: str) -> str:
    return _STAGE_BADGES.get(str(stage), "bg-slate-100 text-slate-700")


@register.filter
def wait_text(value: Any) -> str:
    """A timedelta or seconds as '5 minutes' / '1 hour'."""
    from apps.accounts.adapters import wait_text as _wait_text

    seconds = value.total_seconds() if hasattr(value, "total_seconds") else float(value or 0)
    return _wait_text(seconds)


@register.filter
def who(candidate: Any, blind: bool = False) -> str:
    """A candidate's name, or a neutral reference when blind review mode is on."""
    if blind:
        return f"Candidate {str(candidate.pk)[:8]}"
    return str(candidate)
