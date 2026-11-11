"""Deterministic rule-based resume parser (offline fallback, ADR-0003).

Every value it emits carries the verbatim source line as evidence, so evidence verification
always passes for rule output. It is intentionally conservative: it prefers leaving a field
empty to guessing.
"""

import re

import phonenumbers

from apps.parsing.dates import DATE_RANGE
from apps.parsing.schemas import (
    Contact,
    EducationItem,
    ExperienceItem,
    ResumeExtraction,
    SkillItem,
)
from apps.taxonomy.services import find_skills, skill_name

SECTION_ALIASES: dict[str, set[str]] = {
    "experience": {
        "experience",
        "work experience",
        "professional experience",
        "employment",
        "employment history",
        "work history",
        "career history",
        "relevant experience",
        "professional background",
        "career",
    },
    "education": {
        "education",
        "academic background",
        "qualifications",
        "education & training",
        "education and training",
        "academics",
        "academic qualifications",
    },
    "skills": {
        "skills",
        "technical skills",
        "core competencies",
        "technologies",
        "tech stack",
        "key skills",
        "competencies",
        "tools",
        "skills & tools",
        "skills and tools",
        "technical proficiencies",
        "expertise",
    },
    "summary": {
        "summary",
        "profile",
        "professional summary",
        "about me",
        "about",
        "objective",
        "career objective",
        "personal statement",
    },
    "certifications": {
        "certifications",
        "certificates",
        "licenses",
        "licenses & certifications",
        "licenses and certifications",
        "certification",
    },
    "languages": {"languages", "spoken languages"},
    "projects": {"projects", "selected projects", "personal projects"},
    "other": {
        "interests",
        "hobbies",
        "references",
        "awards",
        "publications",
        "volunteering",
        "volunteer experience",
        "achievements",
        "honors",
    },
}
_HEADER_LOOKUP = {alias: name for name, aliases in SECTION_ALIASES.items() for alias in aliases}

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL = re.compile(
    r"(?:https?://)?(?:www\.)?(?:linkedin\.com|github\.com|gitlab\.com)/[\w\-/.%]+"
    r"|https?://[\w\-.]+\.[a-z]{2,}[\w\-/.%?=&]*",
    re.I,
)
TITLE_WORDS = re.compile(
    r"\b(engineer|developer|programmer|manager|analyst|designer|scientist|consultant|lead|"
    r"director|intern|architect|specialist|administrator|officer|coordinator|head|vp|"
    r"president|founder|co-founder|associate|assistant|technician|researcher|recruiter|"
    r"accountant|executive|strategist|writer|editor|teacher|nurse|sre|devops|cto|ceo|cfo)\b",
    re.I,
)
DEGREE = re.compile(
    r"\b(ph\.?\s?d|doctorate|doctor of|m\.?\s?sc|m\.?s\.?|master'?s?|mba|m\.?\s?tech|m\.?e\.|"
    r"m\.?a\.|b\.?\s?sc|b\.?s\.?|bachelor'?s?|b\.?\s?tech|b\.?e\.|b\.?a\.|b\.?com|"
    r"associate'?s? degree|diploma|high school|a-levels|ged)\b",
    re.I,
)
INSTITUTION = re.compile(
    r"\b(university|college|institute|school|academy|polytechnic|"
    r"universit[äy]t|école|iit|mit)\b",
    re.I,
)
SEPARATORS = re.compile(r"\s*(?:\||,|•|·| – | — | - | @ | at )\s*")
US_STATES = set(
    [
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
        "DC",
    ]
)
LOCATION = re.compile(r"\b([A-Z][a-zA-Z.'\- ]{1,40}),\s*([A-Z]{2}|[A-Z][a-zA-Z ]{2,30})\b")


def _header_name(line: str) -> str | None:
    clean = re.sub(r"[^a-z& ]", "", line.lower()).strip()
    if not clean or len(clean.split()) > 5:
        return None
    return _HEADER_LOOKUP.get(clean)


def split_sections(text: str) -> dict[str, list[tuple[int, str]]]:
    """section -> [(line_index, line)]. Lines before the first header go to 'header'."""
    sections: dict[str, list[tuple[int, str]]] = {"header": []}
    current = "header"
    for i, line in enumerate(text.split("\n")):
        name = _header_name(line) if line.strip() else None
        if name:
            current = name
            sections.setdefault(current, [])
            continue
        if line.strip():
            sections.setdefault(current, []).append((i, line.strip()))
    return sections


_DATEY = re.compile(
    r"(?:19|20)\d{2}\s*[-/.]\s*\d{1,2}\b|\b\d{1,2}\s*/\s*(?:19|20)\d{2}|"
    r"(?:19|20)\d{2}\s*[-–]\s*(?:19|20)\d{2}"
)


def _phones(text: str) -> list[str]:
    found: list[str] = []
    # Narrow columns wrap numbers across lines: "+1 415\n555 1000".
    text = re.sub(r"(\d)[ \t]*\n[ \t]*(\d)", r"\1 \2", text)
    for region in ("US", "GB", "IN", "DE"):
        for m in phonenumbers.PhoneNumberMatcher(
            text, region, leniency=phonenumbers.Leniency.VALID
        ):
            if _DATEY.search(m.raw_string):
                continue  # "2018-04 - 2019" is a date range, not a phone
            formatted = phonenumbers.format_number(m.number, phonenumbers.PhoneNumberFormat.E164)
            if formatted not in found:
                found.append(formatted)
        if found:
            break
    return found


def _looks_like_name(line: str) -> bool:
    if EMAIL.search(line) or re.search(r"\d", line) or len(line) > 50:
        return False
    words = line.replace(",", " ").split()
    return (
        2 <= len(words) <= 4
        and all(w[0].isupper() for w in words if w[0].isalpha())
        and not TITLE_WORDS.search(line)
        and _header_name(line) is None
    )


def parse_contact(header: list[tuple[int, str]], text: str) -> Contact:
    contact = Contact(
        emails=list(dict.fromkeys(EMAIL.findall(text)))[:3],
        phones=_phones(text)[:3],
        links=list(dict.fromkeys(m.group(0) for m in URL.finditer(text)))[:5],
    )
    for _, line in header[:4]:
        if _looks_like_name(line):
            contact.name = line.strip()
            break
    for _, line in header[:8]:
        m = LOCATION.search(EMAIL.sub("", line))
        if m:
            contact.city = m.group(1).strip()
            region = m.group(2).strip()
            contact.country = "United States" if region in US_STATES else region
            break
    return contact


def _title_company(header: str) -> tuple[str, str | None]:
    parts = [p.strip(" ,|-–—") for p in SEPARATORS.split(header) if p and p.strip(" ,|-–—")]
    if not parts:
        return "", None
    title_idx = next((i for i, p in enumerate(parts) if TITLE_WORDS.search(p)), 0)
    title = parts[title_idx]
    rest = [p for i, p in enumerate(parts) if i != title_idx and not LOCATION.fullmatch(p)]
    return title, (rest[0] if rest else None)


def parse_experiences(lines: list[tuple[int, str]]) -> list[ExperienceItem]:
    items: list[ExperienceItem] = []
    current: ExperienceItem | None = None
    for pos, (_, line) in enumerate(lines):
        m = DATE_RANGE.search(line)
        if m:
            header = (line[: m.start()] + " " + line[m.end() :]).strip(" ,|()-–—")
            evidence = line
            if not header or not TITLE_WORDS.search(header):
                prev = lines[pos - 1][1] if pos > 0 else ""
                if (
                    prev
                    and not DATE_RANGE.search(prev)
                    and (current is None or prev not in current.bullets[-1:])
                ):
                    header = f"{prev} | {header}" if header else prev
                    evidence = prev
                    if current is not None and current.bullets and current.bullets[-1] == prev:
                        current.bullets.pop()
            title, company = _title_company(header)
            if not title:
                continue
            if company is None and pos > 0:
                # "Globex Analytics" on its own line above "Lead Data Scientist | 2019 - 2024"
                prev = lines[pos - 1][1]
                if (
                    len(prev.split()) <= 6
                    and not DATE_RANGE.search(prev)
                    and not prev.endswith(".")
                    and not prev.startswith(("•", "-", "*"))
                    and not TITLE_WORDS.search(prev)
                ):
                    company = prev
                    if current is not None and current.bullets and current.bullets[-1] == prev:
                        current.bullets.pop()
            current = ExperienceItem(
                title=title,
                company=company,
                start=m.group("start"),
                end=m.group("end"),
                evidence=evidence,
            )
            items.append(current)
        elif current is not None:
            current.bullets.append(line.lstrip("•-*·▪◦ ").strip())
    return items


def parse_education(lines: list[tuple[int, str]]) -> list[EducationItem]:
    items: list[EducationItem] = []
    for _, line in lines:
        degree_m, inst_m = DEGREE.search(line), INSTITUTION.search(line)
        if not degree_m and not inst_m:
            if items and not items[-1].institution and len(line) < 80:
                items[-1].institution = line
            continue
        dates = DATE_RANGE.search(line)
        single_year = re.findall(r"\b(?:19|20)\d{2}\b", line)
        cleaned = DATE_RANGE.sub("", line) if dates else re.sub(r"\b(?:19|20)\d{2}\b", "", line)
        parts = [p.strip(" ,|-–—()") for p in SEPARATORS.split(cleaned) if p.strip(" ,|-–—()")]
        degree = next((p for p in parts if DEGREE.search(p)), None)
        institution = next((p for p in parts if INSTITUTION.search(p)), None)
        field = None
        if degree and " in " not in degree:
            dm = DEGREE.search(degree)
            cut = (
                dm.end() + (1 if dm and degree[dm.end() : dm.end() + 1] == "." else 0) if dm else 0
            )
            tail = degree[cut:].strip(" .,-") if dm else ""
            if tail and not tail.lower().startswith(("of ", "degree")) and len(tail) < 60:
                degree, field = degree[:cut].strip(), tail
        if degree and " in " in degree:
            degree, field = (s.strip() for s in degree.split(" in ", 1))
        elif degree and field is None:
            others = [p for p in parts if p not in (degree, institution)]
            field = others[0] if others and len(others[0]) < 60 else None
        items.append(
            EducationItem(
                institution=institution,
                degree=degree,
                field_of_study=field,
                start=dates.group("start") if dates else None,
                end=dates.group("end") if dates else (single_year[-1] if single_year else None),
                evidence=line,
            )
        )
    return items


def parse_skills(text: str, skill_lines: list[tuple[int, str]]) -> list[SkillItem]:
    lines = text.split("\n")
    out: dict[str, SkillItem] = {}
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    for mention in find_skills(text):
        name = skill_name(mention.skill_id)
        if name in out:
            continue
        line_idx = max(i for i, o in enumerate(offsets) if o <= mention.start)
        out[name] = SkillItem(name=name, evidence=lines[min(line_idx, len(lines) - 1)].strip())
    # Unknown skills listed in the skills section (kept raw for taxonomy curation)
    for _, line in skill_lines:
        body = line.split(":", 1)[-1]
        for raw in re.split(r"[,;|•·/]", body):
            raw = raw.strip(" .")
            if (
                1 < len(raw) <= 40
                and len(raw.split()) <= 4
                and raw.lower() not in {n.lower() for n in out}
                and not re.search(r"\d{4}", raw)
            ):
                out.setdefault(raw.lower(), SkillItem(name=raw, evidence=line))
    return list(out.values())


def parse(text: str) -> ResumeExtraction:
    sections = split_sections(text)
    header = sections.get("header", [])
    contact = parse_contact(header, text)
    headline = next(
        (
            ln
            for _, ln in header[1:4]
            if TITLE_WORDS.search(ln) and not EMAIL.search(ln) and len(ln) < 90
        ),
        None,
    )
    exp_lines = sections.get("experience") or [(i, ln) for i, ln in header if DATE_RANGE.search(ln)]
    return ResumeExtraction(
        contact=contact,
        headline=headline,
        summary=" ".join(ln for _, ln in sections.get("summary", []))[:1500] or None,
        experiences=parse_experiences(exp_lines),
        education=parse_education(sections.get("education", [])),
        skills=parse_skills(text, sections.get("skills", [])),
        certifications=[ln.lstrip("•-* ") for _, ln in sections.get("certifications", [])][:20],
        languages=[
            p.strip()
            for _, ln in sections.get("languages", [])
            for p in re.split(r"[,;|•]", ln)
            if p.strip()
        ][:10],
    )
