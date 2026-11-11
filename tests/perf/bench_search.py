"""In-process search latency benchmark.

python manage.py shell < tests/perf/bench_search.py   (after `seed_synthetic`)
"""

import statistics
import time

from apps.accounts.models import Organization
from apps.search.services import hybrid_search
from apps.taxonomy.services import canonicalize

org = Organization.objects.get(slug="synthetic-demo")
queries = [
    "Python Django backend engineer",
    "React TypeScript",
    "data scientist PyTorch",
    "Kubernetes Terraform",
    "builds scalable APIs",
    "accessible user interfaces",
]
for mode in ("keyword", "semantic", "hybrid"):
    lat = []
    for i in range(60):
        q = queries[i % len(queries)] + ("" if i < 6 else f" {i}")  # defeat the embedding cache
        f = (
            {"min_years": 3}
            if i % 3 == 0
            else ({"skills_all": [canonicalize("Python")]} if i % 3 == 1 else {})
        )
        t = time.perf_counter()
        hybrid_search(org, q=q, mode=mode, filters=f)
        lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    print(
        f"{mode:8s} p50={statistics.median(lat):.0f}ms p95={lat[int(len(lat) * 0.95) - 1]:.0f}ms"
        f" max={lat[-1]:.0f}ms"
    )
