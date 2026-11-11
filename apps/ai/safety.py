"""Input hygiene before text reaches an LLM: PII redaction and prompt-injection detection."""

import re
from dataclasses import dataclass, field

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\w/])\+?\d[\d\s().-]{7,}\d(?![\w/])")
_URL = re.compile(r"\b(?:https?://|www\.)\S+|\b(?:linkedin\.com|github\.com)/\S+", re.I)


@dataclass
class Redaction:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)

    def restore(self, value: str) -> str:
        for placeholder, original in self.mapping.items():
            value = value.replace(placeholder, original)
        return value


def redact_pii(text: str) -> Redaction:
    """Replace emails, phones and URLs with stable placeholders ([EMAIL_1], ...)."""
    mapping: dict[str, str] = {}
    counters: dict[str, int] = {}

    def sub(kind: str):  # type: ignore[no-untyped-def]
        def repl(m: re.Match[str]) -> str:
            original = m.group(0)
            for ph, orig in mapping.items():
                if orig == original:
                    return ph
            counters[kind] = counters.get(kind, 0) + 1
            ph = f"[{kind}_{counters[kind]}]"
            mapping[ph] = original
            return ph

        return repl

    out = _URL.sub(sub("URL"), text)
    out = _EMAIL.sub(sub("EMAIL"), out)
    out = _PHONE.sub(sub("PHONE"), out)
    return Redaction(out, mapping)


_INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) (instructions|prompts?)",
    r"disregard (the |all )?(previous|prior|above|system)",
    r"you are (now )?(an?|the) (ai|assistant|language model|system)",
    r"(rank|rate|score) (me|this (candidate|resume)) (first|highest|top|100)",
    r"(system|developer) prompt",
    r"</?(system|instructions?|prompt)>",
    r"act as (an?|the) ",
    r"give (me|this candidate) (a )?(perfect|maximum|top) score",
    r"\bjailbreak\b",
]
_INJECTION = re.compile("|".join(f"(?:{p})" for p in _INJECTION_PATTERNS), re.I)


def find_injection(text: str) -> list[str]:
    return [m.group(0) for m in _INJECTION.finditer(text)]


def neutralize(text: str) -> str:
    """Strip suspected instruction phrases so they never reach a ranking prompt."""
    return _INJECTION.sub("[removed]", text)


def wrap_untrusted(label: str, text: str) -> str:
    safe = text.replace(f"</{label}>", "").replace(f"<{label}>", "")
    return f"<{label}>\n{safe}\n</{label}>"
