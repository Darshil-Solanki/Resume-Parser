"""Gemini-backed structured extraction (prompt ``extract_v1``)."""

from pathlib import Path
from typing import Any

from django.conf import settings

from apps.ai.clients import LLMClient
from apps.ai.safety import redact_pii, wrap_untrusted
from apps.parsing.schemas import ResumeExtraction

PROMPT_VERSION = "extract_v1"
SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.txt").read_text()


def llm_extract(
    llm: LLMClient, text: str, *, org_id: Any, pii_redaction: bool = True
) -> ResumeExtraction:
    text = text[: settings.LLM_MAX_INPUT_CHARS]
    redaction = redact_pii(text) if pii_redaction else None
    body = redaction.text if redaction else text
    result = llm.structured(
        feature="extract",
        prompt_version=PROMPT_VERSION,
        system=SYSTEM_PROMPT,
        prompt=wrap_untrusted("resume", body),
        schema=ResumeExtraction,
        org_id=org_id,
    )
    if redaction:  # put real values back so evidence quotes match the original text
        dumped = result.model_dump_json()
        for placeholder, original in redaction.mapping.items():
            dumped = dumped.replace(placeholder, original.replace("\\", "\\\\").replace('"', '\\"'))
        result = ResumeExtraction.model_validate_json(dumped)
    return result
