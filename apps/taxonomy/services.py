"""Skill normalization: alias dictionary, compiled phrase matcher, fuzzy fallback."""

import re
from dataclasses import dataclass
from functools import lru_cache

from django.db import transaction
from django.utils.text import slugify
from rapidfuzz import fuzz, process

from apps.taxonomy.models import Skill, SkillRelation
from apps.taxonomy.seed import RELATED, SKILLS, TAXONOMY_VERSION

FUZZY_THRESHOLD = 92


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


@transaction.atomic
def load_seed() -> tuple[int, int]:
    """Idempotently upsert the seed taxonomy. Returns (skills, relations)."""
    by_name: dict[str, Skill] = {}
    for category, entries in SKILLS.items():
        for entry in entries:
            canonical, *aliases = entry.split("|")
            skill, _ = Skill.objects.update_or_create(
                canonical_name=canonical,
                defaults={
                    "slug": slugify(canonical.replace("+", "plus").replace("#", "sharp"))
                    or slugify(canonical)
                    or canonical.lower(),
                    "category": category,
                    "aliases": aliases,
                },
            )
            by_name[canonical] = skill
    for name, related, weight in RELATED:
        SkillRelation.objects.update_or_create(
            skill=by_name[name], related=by_name[related], defaults={"weight": weight}
        )
    taxonomy_index.cache_clear()
    return len(by_name), len(RELATED)


@dataclass(frozen=True)
class TaxonomyIndex:
    version: str
    lookup: dict[str, int]  # normalized alias/canonical -> skill id
    names: dict[int, str]  # skill id -> canonical
    pattern: re.Pattern[str] | None
    related: dict[int, dict[int, float]]  # skill id -> {related id: weight}


@lru_cache(maxsize=1)
def taxonomy_index() -> TaxonomyIndex:
    lookup: dict[str, int] = {}
    names: dict[int, str] = {}
    for sid, canonical, aliases in Skill.objects.values_list("id", "canonical_name", "aliases"):
        names[sid] = canonical
        for term in [canonical, *aliases]:
            lookup.setdefault(_norm(term), sid)
    related: dict[int, dict[int, float]] = {}
    for a, b, w in SkillRelation.objects.values_list("skill_id", "related_id", "weight"):
        related.setdefault(a, {})[b] = w
    # Longest terms first so "Spring Boot" wins over "Spring". Single letters ("C", "R") only
    # match when written as an uppercase standalone token (handled in find_skills).
    terms = sorted((t for t in lookup if len(t) > 1), key=len, reverse=True)
    pattern = (
        re.compile(
            r"(?<![\w+#.])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w+#])", re.IGNORECASE
        )
        if terms
        else None
    )
    return TaxonomyIndex(TAXONOMY_VERSION, lookup, names, pattern, related)


def canonicalize(raw: str) -> int | None:
    """Map a raw skill string to a skill id (exact alias, then fuzzy)."""
    idx = taxonomy_index()
    key = _norm(raw).strip(".,;:()")
    if not key:
        return None
    if key in idx.lookup:
        return idx.lookup[key]
    if len(key) < 4:  # fuzzy matching short tokens produces nonsense
        return None
    match = process.extractOne(
        key, idx.lookup.keys(), scorer=fuzz.ratio, score_cutoff=FUZZY_THRESHOLD
    )
    return idx.lookup[match[0]] if match else None


@dataclass(frozen=True)
class SkillMention:
    skill_id: int
    text: str
    start: int
    end: int


# Everyday words that are also skills: only count them when capitalized ("Go", "Rust").
AMBIGUOUS_TERMS = frozenset(
    {
        "go",
        "rust",
        "swift",
        "dart",
        "spring",
        "chef",
        "puppet",
        "echo",
        "fiber",
        "gin",
        "lua",
        "julia",
        "ruby",
        "elixir",
        "phoenix",
        "flask",
        "express",
        "ionic",
        "consul",
        "vault",
        "nomad",
        "nats",
        "helm",
        "remix",
        "sketch",
        "excel",
        "oracle",
        "apache",
        "lambda",
        "sales",
        "marketing",
        "serverless",
        "caching",
        "spark",
        "flink",
        "looker",
        "vite",
    }
)

_SINGLE_LETTER = re.compile(r"(?<![\w+#.])(C|R)(?![\w+#])")


def find_skills(text: str) -> list[SkillMention]:
    """All taxonomy skill mentions in ``text`` with character offsets."""
    idx = taxonomy_index()
    mentions: list[SkillMention] = []
    if idx.pattern is not None:
        for m in idx.pattern.finditer(text):
            term = m.group(1)
            if _norm(term) in AMBIGUOUS_TERMS and not term[0].isupper():
                continue
            sid = idx.lookup.get(_norm(term))
            if sid is not None:
                mentions.append(SkillMention(sid, m.group(1), m.start(1), m.end(1)))
    for m in _SINGLE_LETTER.finditer(text):
        # only in comma/pipe separated skill lists, e.g. "C, C++, Python"
        window = text[max(0, m.start() - 2) : m.end() + 2]
        sid = idx.lookup.get(m.group(1).lower())
        if sid is not None and re.search(r"[,|/]", window):
            mentions.append(SkillMention(sid, m.group(1), m.start(1), m.end(1)))
    return mentions


def skill_name(skill_id: int) -> str:
    return taxonomy_index().names.get(skill_id, "")


def related_weight(have: int, want: int) -> float:
    """How much having ``have`` counts toward ``want`` (0 if unrelated)."""
    idx = taxonomy_index()
    return max(
        idx.related.get(have, {}).get(want, 0.0), idx.related.get(want, {}).get(have, 0.0) * 0.5
    )
