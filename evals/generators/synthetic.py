"""Deterministic synthetic resume generator with ground truth (dataset ``synthetic_v1``).

Resumes are rendered from structured truth in several layouts and formats, so parsing
metrics need no hand labelling. Diversity is deliberate: international name formats,
non-US degrees, DD/MM and ISO dates, two-line role headers. Everything is fictional.
"""

import random
from dataclasses import asdict, dataclass, field

FIRST = [
    "Aisha",
    "Wei",
    "Mateo",
    "Priya",
    "Oluwaseun",
    "Sofia",
    "Hiroshi",
    "Fatima",
    "Liam",
    "Ana",
    "Dmitri",
    "Chen",
    "Amara",
    "Jonas",
    "Lucía",
    "Arjun",
    "Nguyen",
    "Zara",
    "Kwame",
    "Ingrid",
    "Omar",
    "Mei",
    "Santiago",
    "Leila",
    "Tomasz",
    "Yuki",
    "Emeka",
    "Isabela",
]
LAST = [
    "Okafor",
    "Zhang",
    "García",
    "Sharma",
    "Adeyemi",
    "Rossi",
    "Tanaka",
    "Al-Sayed",
    "O'Brien",
    "Silva",
    "Ivanov",
    "Wang",
    "Mensah",
    "Müller",
    "Fernández",
    "Patel",
    "Tran",
    "Khan",
    "Boateng",
    "Larsen",
    "Haddad",
    "Lin",
    "Morales",
    "Nasser",
    "Kowalski",
    "Sato",
]
CITIES = [
    ("Berlin", "Germany"),
    ("Lagos", "Nigeria"),
    ("Bangalore", "India"),
    ("Toronto", "Canada"),
    ("São Paulo", "Brazil"),
    ("Austin", "TX"),
    ("London", "UK"),
    ("Seattle", "WA"),
    ("Singapore", "Singapore"),
    ("Madrid", "Spain"),
]
COMPANIES = [
    "Northwind Labs",
    "Bluefin Systems",
    "Quantis",
    "Helios Health",
    "Orbital Pay",
    "Lumen Analytics",
    "Cobalt Robotics",
    "Verdant Energy",
    "Atlas Logistics",
    "Nimbus Cloud",
    "Kestrel Security",
    "Juniper Retail",
]
TRACKS = {
    "backend": (
        [
            "Software Engineer",
            "Backend Engineer",
            "Senior Backend Engineer",
            "Staff Software Engineer",
        ],
        [
            "Python",
            "Django",
            "PostgreSQL",
            "Redis",
            "Docker",
            "Kubernetes",
            "AWS",
            "Go",
            "Kafka",
            "Celery",
            "FastAPI",
            "Terraform",
            "GraphQL",
            "Microservices",
        ],
    ),
    "frontend": (
        ["Frontend Developer", "UI Engineer", "Senior Frontend Engineer"],
        [
            "JavaScript",
            "TypeScript",
            "React",
            "Next.js",
            "CSS",
            "HTML",
            "Jest",
            "Webpack",
            "Figma",
            "Accessibility",
            "Redux",
            "Vue",
        ],
    ),
    "data": (
        ["Data Analyst", "Data Scientist", "Senior Data Scientist", "ML Engineer"],
        [
            "Python",
            "pandas",
            "SQL",
            "PyTorch",
            "scikit-learn",
            "Tableau",
            "Airflow",
            "Snowflake",
            "Apache Spark",
            "Statistics",
            "TensorFlow",
            "dbt",
        ],
    ),
    "devops": (
        ["DevOps Engineer", "Site Reliability Engineer", "Platform Engineer"],
        [
            "Kubernetes",
            "Terraform",
            "AWS",
            "Docker",
            "Prometheus",
            "Grafana",
            "Linux",
            "Ansible",
            "GitHub Actions",
            "Helm",
            "Google Cloud",
            "Bash scripting",
        ],
    ),
}
DEGREES = [
    ("B.Sc.", "Computer Science", "bachelor"),
    ("Bachelor of Engineering", "Electronics", "bachelor"),
    ("M.Sc.", "Data Science", "master"),
    ("MBA", "", "master"),
    ("B.Tech", "Information Technology", "bachelor"),
    ("PhD", "Statistics", "doctorate"),
    ("Master of Science", "Software Engineering", "master"),
]
UNIS = [
    "University of Lagos",
    "Technical University of Munich",
    "University of Toronto",
    "Indian Institute of Technology Delhi",
    "Universidad de Buenos Aires",
    "National University of Singapore",
    "University of Edinburgh",
    "State University",
]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass
class TruthExperience:
    title: str
    company: str
    start: tuple[int, int]
    end: tuple[int, int] | None  # None = present
    skills: list[str]


@dataclass
class TruthResume:
    id: str
    track: str
    layout: str
    fmt: str
    name: str
    email: str
    phone: str
    city: str
    country: str
    experiences: list[TruthExperience]
    degree: str
    field_of_study: str
    degree_level: str
    institution: str
    grad_year: int
    skills: list[str] = field(default_factory=list)
    text: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _fmt_date(rng: random.Random, ym: tuple[int, int] | None, style: str) -> str:
    if ym is None:
        return rng.choice(["Present", "Current", "present"])
    y, m = ym
    return {
        "mon": f"{MONTHS[m - 1]} {y}",
        "num": f"{m:02d}/{y}",
        "iso": f"{y}-{m:02d}",
        "year": str(y),
    }[style]


def generate(n: int = 100, seed: int = 7) -> list[TruthResume]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        track = rng.choice(list(TRACKS))
        titles, pool = TRACKS[track]
        city, country = rng.choice(CITIES)
        first, last = rng.choice(FIRST), rng.choice(LAST)
        n_exp = rng.randint(1, 4)
        year = 2025
        exps = []
        for j in range(n_exp):
            dur = rng.randint(10, 48)
            end = None if j == 0 else (year, rng.randint(1, 12))
            end_ord = (2026 * 12 + 9) if end is None else end[0] * 12 + end[1] - 1
            s_ord = end_ord - dur
            start = (s_ord // 12, s_ord % 12 + 1)
            exps.append(
                TruthExperience(
                    title=titles[min(len(titles) - 1, n_exp - 1 - j + rng.randint(0, 1))],
                    company=rng.choice(COMPANIES),
                    start=start,
                    end=end,
                    skills=rng.sample(pool, rng.randint(2, 4)),
                )
            )
            year = start[0] - rng.randint(0, 1)
        degree, fld, level = rng.choice(DEGREES)
        listed = sorted(set(rng.sample(pool, rng.randint(3, 6))))
        r = TruthResume(
            id=f"syn-{i:04d}",
            track=track,
            layout=rng.choice(["classic", "pipes", "compact", "prose", "two_column"]),
            fmt=rng.choice(["txt", "pdf", "docx"]),
            name=f"{first} {last}",
            email=f"{first.lower()}.{last.lower().replace(chr(39), '')}{i}@example.com".encode(
                "ascii", "ignore"
            ).decode(),
            phone=f"+1 415 555 {1000 + i:04d}",
            city=city,
            country=country,
            experiences=exps,
            degree=degree,
            field_of_study=fld,
            degree_level=level,
            institution=rng.choice(UNIS),
            grad_year=year - rng.randint(0, 2),
        )
        r.skills = sorted(set(listed) | {s for e in exps for s in e.skills})
        r.text = render(r, rng, listed)
        out.append(r)
    return out


def render(r: TruthResume, rng: random.Random, listed: list[str]) -> str:
    style = rng.choice(["mon", "num", "iso", "mon"])
    loc = f"{r.city}, {r.country}"
    lines: list[str] = []
    if r.layout == "prose":
        # Harder: "Title at Company (dates)", en-dash/"to" ranges, skills only in prose,
        # sometimes no phone and no skills section.
        if rng.random() < 0.4:
            r.phone = ""
        lines += [
            r.name,
            " / ".join(x for x in [r.email, r.phone] if x),
            loc,
            "",
            "Professional Experience",
        ]
        for e in r.experiences:
            sep = rng.choice([" – ", " to ", "—"])
            dates = f"{_fmt_date(rng, e.start, style)}{sep}{_fmt_date(rng, e.end, style)}"
            lines += [
                f"{e.title} at {e.company} ({dates})",
                f"Worked mostly with {' and '.join(e.skills)} on customer-facing work.",
            ]
        lines += [
            "",
            "Education",
            f"{r.institution} — {r.degree}{' ' + r.field_of_study if r.field_of_study else ''}, {r.grad_year}",
        ]
        r.skills = sorted({s for e in r.experiences for s in e.skills})
        return "\n".join(lines)
    if r.layout == "compact":
        lines += [r.name, f"{r.email} · {r.phone} · {loc}", "", "PROFESSIONAL EXPERIENCE"]
    else:
        lines += [
            r.name,
            f"{r.email} | {r.phone}",
            loc,
            "",
            "Summary",
            f"{r.experiences[0].title} focused on {', '.join(r.skills[:2])}.",
            "",
            "Experience",
        ]
    for e in r.experiences:
        dates = f"{_fmt_date(rng, e.start, style)} - {_fmt_date(rng, e.end, style)}"
        if r.layout == "pipes":
            lines += [e.company, f"{e.title} | {dates}"]
        else:
            lines += [f"{e.title}, {e.company}, {dates}"]
        lines += [
            f"• Delivered projects using {', '.join(e.skills)}.",
            "• Collaborated with cross-functional teams.",
        ]
    lines += ["", "EDUCATION" if r.layout == "compact" else "Education"]
    deg = f"{r.degree} in {r.field_of_study}" if r.field_of_study else r.degree
    lines += [f"{deg}, {r.institution}, {r.grad_year - 3} - {r.grad_year}"]
    lines += ["", "SKILLS" if r.layout == "compact" else "Skills", ", ".join(listed)]
    return "\n".join(lines)


def _two_column_pdf(r: TruthResume) -> bytes:
    """Sidebar (contact + skills) on the left, experience on the right."""
    import pymupdf

    lines = r.text.split("\n")
    exp_start = next(
        i for i, ln in enumerate(lines) if ln in {"Experience", "PROFESSIONAL EXPERIENCE"}
    )
    skills_start = next(i for i, ln in enumerate(lines) if ln in {"Skills", "SKILLS"})
    left = "\n".join(lines[:exp_start] + [""] + lines[skills_start:])
    right = "\n".join(lines[exp_start:skills_start])
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(pymupdf.Rect(30, 40, 200, 800), left, fontsize=9)
    page.insert_textbox(pymupdf.Rect(220, 40, 580, 800), right, fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def to_bytes(r: TruthResume) -> tuple[str, bytes]:
    from tests.fixtures.files import make_docx, make_pdf

    if r.layout == "two_column":
        return f"{r.id}.pdf", _two_column_pdf(r)
    if r.fmt == "pdf":
        return f"{r.id}.pdf", make_pdf(r.text)
    if r.fmt == "docx":
        return f"{r.id}.docx", make_docx(r.text)
    return f"{r.id}.txt", r.text.encode()
