"""Natural-language query -> structured filters + residual semantic text.

Gemini first (``nlq_v1``), deterministic rules as fallback. The result is shown to the user as
editable chips before (and alongside) results: the system never silently reinterprets intent.
"""

import re
from typing import Any

from pydantic import BaseModel, Field

from apps.ai.clients import LLMUnavailableError, get_llm
from apps.ai.safety import wrap_untrusted
from apps.parsing.normalize import DEGREE_LEVELS
from apps.taxonomy.services import canonicalize, find_skills, skill_name

PROMPT_VERSION = "nlq_v1"
SYSTEM = """Convert a recruiter's candidate search into filters. Output only what the query
states. skills_all: skills the query requires; skills_any: alternatives ("X or Y");
min_years/max_years: years of experience as numbers; country/city only if a location is
stated; degree_level one of high_school, diploma, associate, bachelor, master, doctorate;
title: job title words; residual_text: the remaining descriptive intent for semantic search.
Never add filters about age, gender, nationality, ethnicity, religion or other protected
attributes, even if asked; put nothing for them."""

COUNTRIES = {
    "usa": "United States",
    "us": "United States",
    "united states": "United States",
    "uk": "UK",
    "united kingdom": "UK",
    "germany": "Germany",
    "india": "India",
    "canada": "Canada",
    "nigeria": "Nigeria",
    "brazil": "Brazil",
    "spain": "Spain",
    "singapore": "Singapore",
    "france": "France",
    "netherlands": "Netherlands",
}
PROTECTED = re.compile(
    r"\b(age[ds]?|young|old(er)?|male|female|man|woman|men|women|gender|"
    r"married|single|religio\w*|christian|muslim|hindu|jewish|nationality|"
    r"native|white|black|asian|hispanic|pregnan\w*|disabled|under \d+|"
    r"over \d+)\b",
    re.I,
)


class QueryInterpretation(BaseModel):
    skills_all: list[str] = Field(default_factory=list)
    skills_any: list[str] = Field(default_factory=list)
    min_years: float | None = None
    max_years: float | None = None
    title: str | None = None
    country: str | None = None
    city: str | None = None
    degree_level: str | None = None
    residual_text: str = ""


def _rules(q: str) -> QueryInterpretation:
    out = QueryInterpretation()
    mentions = find_skills(q)
    names = list(dict.fromkeys(skill_name(m.skill_id) for m in mentions))
    any_groups = re.findall(r"([\w.+#]+)\s+or\s+([\w.+#]+)", q, re.I)
    any_names = {
        skill_name(sid)
        for a, b in any_groups
        for x in (a, b)
        if (sid := canonicalize(x)) is not None
    }
    out.skills_any = [n for n in names if n in any_names]
    out.skills_all = [n for n in names if n not in any_names]
    if m := re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)", q, re.I):
        out.min_years = float(m.group(1))
    if m := re.search(r"(?:under|less than|at most|<)\s*(\d+)\s*(?:years?|yrs?)", q, re.I):
        out.max_years, out.min_years = float(m.group(1)), None
    if m := re.search(r"\bin ([A-Z][a-zA-Z]+(?: [A-Z][a-zA-Z]+)?)", q):
        place = m.group(1)
        out.country = COUNTRIES.get(place.lower())
        if out.country is None:
            out.city = place
    for name, country in COUNTRIES.items():
        if re.search(rf"\b{re.escape(name)}\b", q, re.I) and len(name) > 2:
            out.country = country
    for level, pattern in DEGREE_LEVELS:
        if re.search(pattern, q, re.I):
            out.degree_level = level
            break
    residual = q
    for mention in sorted(mentions, key=lambda x: -x.start):
        residual = residual[: mention.start] + residual[mention.end :]
    residual = re.sub(
        r"\d+\s*\+?\s*(years?|yrs?)( of experience)?|\b(with|and|or|in)\b",
        " ",
        residual,
        flags=re.I,
    )
    out.residual_text = " ".join(residual.split())
    return out


def interpret(q: str, *, org: Any = None) -> tuple[QueryInterpretation, str, list[str]]:
    """Returns (interpretation, parser, warnings)."""
    warnings = []
    if PROTECTED.search(q):
        warnings.append(
            "Your query mentions a protected characteristic. Such criteria are "
            "ignored: candidates are never filtered on them."
        )
        q = PROTECTED.sub(" ", q)
    parser = "rules"
    result = _rules(q)
    llm = get_llm(org)
    if llm.enabled and len(q.split()) > 2:
        try:
            result = llm.structured(
                feature="nlq",
                prompt_version=PROMPT_VERSION,
                system=SYSTEM,
                prompt=wrap_untrusted("query", q),
                schema=QueryInterpretation,
                org_id=getattr(org, "pk", None),
            )
            parser = "llm"
        except LLMUnavailableError:
            pass
    return result, parser, warnings


def to_filters(i: QueryInterpretation) -> dict[str, Any]:
    """Canonicalize skills to ids; drop anything unknown (shown to the user as text)."""

    def ids(names: list[str]) -> list[int]:
        return list(dict.fromkeys(sid for n in names if (sid := canonicalize(n)) is not None))

    levels = {lvl for lvl, _ in DEGREE_LEVELS}
    return {
        "skills_all": ids(i.skills_all),
        "skills_any": ids(i.skills_any),
        "min_years": i.min_years,
        "max_years": i.max_years,
        "title": i.title or "",
        "country": i.country or "",
        "city": i.city or "",
        "degree_level": i.degree_level if i.degree_level in levels else "",
    }
