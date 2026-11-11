"""Parsing metrics against synthetic ground truth."""

from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz

from evals.generators.synthetic import TruthResume


@dataclass
class Counter:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    def f1(self) -> dict[str, float]:
        p = self.tp / (self.tp + self.fp) if self.tp + self.fp else 0.0
        r = self.tp / (self.tp + self.fn) if self.tp + self.fn else 0.0
        return {
            "precision": round(p, 3),
            "recall": round(r, 3),
            "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0,
        }


@dataclass
class Report:
    n: int = 0
    exact: dict[str, int] = field(
        default_factory=lambda: {"name": 0, "email": 0, "phone": 0, "degree_level": 0}
    )
    skills: Counter = field(default_factory=Counter)
    experiences: Counter = field(default_factory=Counter)
    dates_total: int = 0
    dates_correct: int = 0
    dropped_items: int = 0
    extracted_items: int = 0
    by_layout: dict[str, Counter] = field(default_factory=dict)

    def add(self, truth: TruthResume, profile: dict[str, Any]) -> None:
        self.n += 1
        c = profile["contact"]
        self.exact["name"] += (c["name"] or "").lower() == truth.name.lower()
        self.exact["email"] += truth.email in c["emails"]
        digits = "".join(ch for ch in truth.phone if ch.isdigit())
        self.exact["phone"] += (not digits and not c["phones"]) or any(
            digits in p.replace("+", "") for p in c["phones"]
        )
        self.exact["degree_level"] += any(
            e["degree_level"] == truth.degree_level for e in profile["education"]
        )
        got = {s["name"].lower() for s in profile["skills"] if s["skill_id"]}
        want = {s.lower() for s in truth.skills}
        self.skills.tp += len(got & want)
        self.skills.fp += len(got - want)
        self.skills.fn += len(want - got)
        layout = self.by_layout.setdefault(truth.layout, Counter())
        unmatched = list(profile["experiences"])
        for t in truth.experiences:
            best = max(
                unmatched,
                default=None,
                key=lambda e: fuzz.ratio(
                    f"{e['title']} {e['company']}".lower(), f"{t.title} {t.company}".lower()
                ),
            )
            if (
                best
                and fuzz.ratio(
                    f"{best['title']} {best['company']}".lower(), f"{t.title} {t.company}".lower()
                )
                >= 85
            ):
                unmatched.remove(best)
                self.experiences.tp += 1
                layout.tp += 1
                self.dates_total += 1
                s = best["start"] or {}
                start_ok = s.get("year") == t.start[0] and s.get("month") in (t.start[1], None)
                end_ok = (
                    best["is_current"]
                    if t.end is None
                    else ((best["end"] or {}).get("year") == t.end[0])
                )
                self.dates_correct += bool(start_ok and end_ok)
            else:
                self.experiences.fn += 1
                layout.fn += 1
        self.experiences.fp += len(unmatched)
        layout.fp += len(unmatched)
        self.dropped_items += len(profile.get("dropped", []))
        self.extracted_items += (
            len(profile["experiences"])
            + len(profile["skills"])
            + len(profile["education"])
            + len(profile.get("dropped", []))
        )

    def summary(self) -> dict[str, Any]:
        n = max(self.n, 1)
        return {
            "n": self.n,
            "name_accuracy": round(self.exact["name"] / n, 3),
            "email_accuracy": round(self.exact["email"] / n, 3),
            "phone_accuracy": round(self.exact["phone"] / n, 3),
            "degree_level_accuracy": round(self.exact["degree_level"] / n, 3),
            "skills": self.skills.f1(),
            "experiences": self.experiences.f1(),
            "date_accuracy": round(self.dates_correct / max(self.dates_total, 1), 3),
            "unverified_rate": round(self.dropped_items / max(self.extracted_items, 1), 3),
            "experiences_by_layout": {k: v.f1() for k, v in sorted(self.by_layout.items())},
        }
