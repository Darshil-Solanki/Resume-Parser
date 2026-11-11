"""parse_document: rules (always) + LLM (when available) -> merge -> normalize -> store."""

from typing import Any

import structlog
from django.db import transaction

from apps.ai.clients import LLMUnavailableError, get_llm
from apps.ai.safety import find_injection
from apps.documents.models import Document, ExtractedText
from apps.parsing import rules
from apps.parsing.llm_parser import PROMPT_VERSION, llm_extract
from apps.parsing.models import ParseResult
from apps.parsing.normalize import Normalizer
from apps.parsing.schemas import ResumeExtraction, SkillItem

log = structlog.get_logger(__name__)
PARSER_VERSION = "1.0"
LOW_CONFIDENCE = 0.6


def merge(llm: ResumeExtraction | None, rule: ResumeExtraction) -> ResumeExtraction:
    """LLM is primary; regex wins for contact details; rules fill gaps."""
    if llm is None:
        return rule
    merged = llm.model_copy(deep=True)
    merged.contact.emails = list(dict.fromkeys(rule.contact.emails + llm.contact.emails))
    merged.contact.phones = rule.contact.phones or llm.contact.phones
    merged.contact.links = list(dict.fromkeys(rule.contact.links + llm.contact.links))
    merged.contact.name = llm.contact.name or rule.contact.name
    merged.contact.city = llm.contact.city or rule.contact.city
    merged.contact.country = llm.contact.country or rule.contact.country
    if not merged.experiences:
        merged.experiences = rule.experiences
    if not merged.education:
        merged.education = rule.education
    seen = {s.name.lower() for s in merged.skills}
    merged.skills += [
        SkillItem(name=s.name, evidence=s.evidence)
        for s in rule.skills
        if s.name.lower() not in seen
    ]
    merged.certifications = merged.certifications or rule.certifications
    merged.summary = merged.summary or rule.summary
    return merged


def profile_confidence(profile: dict[str, Any]) -> float:
    parts = [e["confidence"] for e in profile["experiences"]] + [
        e["confidence"] for e in profile["education"]
    ]
    base = sum(parts) / len(parts) if parts else 0.3
    if not profile["contact"]["name"]:
        base -= 0.15
    if not profile["experiences"]:
        base -= 0.2
    return round(max(min(base, 1.0), 0.0), 2)


@transaction.atomic
def parse_document(doc: Document) -> dict[str, Any]:
    extracted = ExtractedText.objects.for_org(doc.org_id).get(document=doc)
    text = extracted.text
    rule_result = rules.parse(text)
    org = doc.org
    llm = get_llm(org)
    llm_result: ResumeExtraction | None = None
    llm_status = "disabled"
    if llm.enabled:
        try:
            llm_result = llm_extract(
                llm, text, org_id=doc.org_id, pii_redaction=bool(org.setting("pii_redaction"))
            )
            llm_status = "done"
        except LLMUnavailableError as exc:
            llm_status = f"unavailable:{exc.reason}"
            log.info("parse.llm_unavailable", reason=exc.reason)

    ParseResult.objects.for_org(doc.org_id).filter(document=doc).update(is_current=False)
    common = {"org_id": doc.org_id, "document": doc, "parser_version": PARSER_VERSION}
    ParseResult.all_objects.create(parser="rules", payload=rule_result.model_dump(), **common)
    if llm_result is not None:
        ParseResult.all_objects.create(
            parser="llm",
            payload=llm_result.model_dump(),
            prompt_version=PROMPT_VERSION,
            llm_model=llm.model,
            **common,
        )
    normalizer = Normalizer(text, extracted.page_spans)
    profile = normalizer.run(
        merge(llm_result, rule_result), parser="merged" if llm_result else "rules"
    )
    injection = find_injection(text)
    profile["flags"] = sorted(
        set(profile["flags"])
        | ({"prompt_injection_suspected"} if injection else set())
        | ({"hidden_text"} if doc.flags.get("hidden_text") else set())
    )
    profile["llm_status"] = llm_status
    profile["confidence"] = profile_confidence(profile)
    ParseResult.all_objects.create(
        parser="merged",
        payload=profile,
        prompt_version=PROMPT_VERSION if llm_result else "",
        llm_model=llm.model if llm_result else "",
        **common,
    )
    Document.objects.for_org(doc.org_id).filter(pk=doc.pk).update(
        flags={
            **doc.flags,
            "llm_pending": llm_status.startswith("unavailable"),
            "prompt_injection_suspected": bool(injection),
        }
    )
    doc.refresh_from_db(fields=["flags"])
    return profile


def current_profile(doc: Document) -> dict[str, Any] | None:
    pr = (
        ParseResult.objects.for_org(doc.org_id)
        .filter(document=doc, parser="merged", is_current=True)
        .order_by("-created_at")
        .first()
    )
    return pr.payload if pr else None
