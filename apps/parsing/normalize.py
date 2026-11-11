"""Turn a ``ResumeExtraction`` into a normalized, evidence-linked profile (plain JSON).

Output is what ``candidates.services`` persists and what search/ranking consume.
"""

import re
from datetime import date
from typing import Any

from apps.parsing.dates import YearMonth, merged_months, parse_date
from apps.parsing.evidence import locate
from apps.parsing.schemas import ResumeExtraction
from apps.taxonomy.services import canonicalize, find_skills, skill_name

SENIORITY = [
    ("intern", r"\b(intern|internship|trainee|apprentice)\b"),
    ("junior", r"\b(junior|jr\.?|entry[- ]level|graduate)\b"),
    ("principal", r"\b(principal|distinguished|fellow)\b"),
    ("staff", r"\bstaff\b"),
    ("director", r"\b(director|vp|vice president|head of|chief|cto|ceo|cfo|coo)\b"),
    ("manager", r"\b(manager|mgr)\b"),
    ("lead", r"\b(lead|tech lead|team lead)\b"),
    ("senior", r"\b(senior|sr\.?|snr)\b"),
]
DEGREE_LEVELS = [
    ("doctorate", r"ph\.?\s?d|doctor"),
    ("master", r"m\.?\s?sc|\bm\.?s\.?\b|master|mba|m\.?\s?tech|\bm\.?e\.|\bm\.?a\."),
    ("bachelor", r"b\.?\s?sc|\bb\.?s\.?\b|bachelor|b\.?\s?tech|\bb\.?e\.|\bb\.?a\.|b\.?com"),
    ("associate", r"associate"),
    ("diploma", r"diploma|certificate"),
    ("high_school", r"high school|a-levels|ged|secondary"),
]


def seniority_of(title: str) -> str:
    t = title.lower()
    for level, pattern in SENIORITY:
        if re.search(pattern, t):
            return level
    return "mid"


def normalize_title(title: str) -> str:
    t = re.sub(
        r"\b(senior|sr\.?|junior|jr\.?|lead|staff|principal|i{1,3}|iv|[1-4])\b",
        "",
        title,
        flags=re.I,
    )
    return re.sub(r"\s+", " ", t).strip(" ,-") or title


def degree_level(degree: str | None) -> str:
    d = (degree or "").lower()
    for level, pattern in DEGREE_LEVELS:
        if re.search(pattern, d):
            return level
    return "other" if d else ""


def _ym(v: YearMonth | None) -> dict[str, int | None] | None:
    return {"year": v.year, "month": v.month} if v else None


class Normalizer:
    def __init__(self, text: str, page_spans: list[dict[str, int]], today: date | None = None):
        self.text = text
        self.lowered = text.lower()
        self.page_spans = page_spans
        self.today = today or date.today()
        self.dropped: list[str] = []

    def evidence(self, *quotes: str | None) -> list[dict[str, object]]:
        for q in quotes:
            if q:
                span = locate(q, self.text, self.page_spans, self.lowered)
                if span:
                    return [span.as_dict()]
        return []

    def run(self, ex: ResumeExtraction, *, parser: str) -> dict[str, Any]:
        flags: list[str] = []
        experiences: list[dict[str, Any]] = []
        intervals: list[tuple[int, int]] = []
        for i, item in enumerate(ex.experiences):
            ev = self.evidence(item.evidence, f"{item.title}", item.company)
            if not ev:
                self.dropped.append(f"experience:{item.title}")
                continue
            start, _ = parse_date(item.start, self.today)
            end, current = parse_date(item.end, self.today)
            item_flags = []
            if start and end and end.ordinal(True) < start.ordinal():
                item_flags.append("end_before_start")
            if start and start.year > self.today.year:
                item_flags.append("start_in_future")
            if start and end and not item_flags:
                intervals.append((start.ordinal(), end.ordinal(end=not current)))
            flags.extend(item_flags)
            description = "\n".join(item.bullets)[:4000]
            experiences.append(
                {
                    "ordinal": i,
                    "title": item.title[:200],
                    "normalized_title": normalize_title(item.title)[:200],
                    "seniority": seniority_of(item.title),
                    "company": (item.company or "")[:200],
                    "location": (item.location or "")[:200],
                    "start": _ym(start),
                    "end": None if current else _ym(end),
                    "is_current": current,
                    "date_precision": (start.precision if start else ""),
                    "months": (end.ordinal(not current) - start.ordinal() + 1)
                    if start and end and not item_flags
                    else None,
                    "description": description,
                    "evidence": ev,
                    "confidence": 0.9 if parser != "rules" else 0.65,
                    "flags": item_flags,
                    "skill_ids": sorted(
                        {m.skill_id for m in find_skills(f"{item.title}\n{description}")}
                    ),
                }
            )

        education: list[dict[str, Any]] = []
        for edu in ex.education:
            ev = self.evidence(edu.evidence, edu.institution, edu.degree)
            if not ev:
                self.dropped.append(f"education:{edu.institution}")
                continue
            start, _ = parse_date(edu.start, self.today)
            end, _ = parse_date(edu.end, self.today)
            education.append(
                {
                    "institution": (edu.institution or "")[:200],
                    "degree": (edu.degree or "")[:200],
                    "degree_level": degree_level(edu.degree),
                    "field": (edu.field_of_study or "")[:200],
                    "start_year": start.year if start else None,
                    "end_year": end.year if end else None,
                    "evidence": ev,
                    "confidence": 0.9 if parser != "rules" else 0.6,
                }
            )

        skills: dict[str, dict[str, Any]] = {}
        for sk in ex.skills:
            ev = self.evidence(sk.evidence, sk.name)
            if not ev:
                self.dropped.append(f"skill:{sk.name}")
                continue
            sid = canonicalize(sk.name)
            key = f"id:{sid}" if sid else f"raw:{sk.name.lower()}"
            if key in skills:
                continue
            months = sum(e["months"] or 0 for e in experiences if sid and sid in e["skill_ids"])
            last = (
                max(
                    (e["end"] or {"year": self.today.year})["year"]
                    for e in experiences
                    if sid and sid in e["skill_ids"]
                )
                if sid and any(sid in e["skill_ids"] for e in experiences)
                else None
            )
            skills[key] = {
                "skill_id": sid,
                "name": skill_name(sid) if sid else sk.name[:120],
                "raw_text": sk.name[:120],
                "months": months or None,
                "last_used_year": last,
                "evidence": ev,
                "confidence": 0.9 if parser != "rules" else 0.7,
            }

        contact = ex.contact
        emails = [e.lower() for e in contact.emails if e.lower() in self.lowered]
        phones = list(dict.fromkeys(contact.phones))
        name = contact.name if contact.name and contact.name.lower() in self.lowered else None
        if self.dropped:
            flags.append("unverified_items_dropped")
        current_exp = next(
            (e for e in experiences if e["is_current"]), experiences[0] if experiences else None
        )
        return {
            "parser": parser,
            "contact": {
                "name": name,
                "emails": emails[:3],
                "phones": phones[:3],
                "city": contact.city,
                "country": contact.country,
                "links": [lk for lk in contact.links if lk.lower() in self.lowered][:5],
            },
            "headline": ex.headline,
            "summary": ex.summary,
            "current_title": current_exp["title"] if current_exp else "",
            "total_experience_months": merged_months(intervals),
            "experiences": experiences,
            "education": education,
            "skills": list(skills.values()),
            "certifications": [c for c in ex.certifications if c.lower()[:20] in self.lowered][:20],
            "languages": ex.languages[:10],
            "flags": sorted(set(flags)),
            "dropped": self.dropped[:50],
        }
