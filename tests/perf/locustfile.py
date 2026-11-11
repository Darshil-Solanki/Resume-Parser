"""HTTP load test: `locust -f tests/perf/locustfile.py --host https://your-host`.

Set LOCUST_EMAIL and LOCUST_PASSWORD to a recruiter in a seeded org (no TOTP needed for
recruiters). Each simulated user signs in through the normal login form.
Targets: search p95 < 500 ms at 20 users.
"""

import os
import random
import re

from locust import HttpUser, between, task

QUERIES = [
    "Python Django backend engineer",
    "React TypeScript",
    "data scientist PyTorch",
    "Kubernetes Terraform AWS",
    "builds scalable APIs",
    "accessible user interfaces",
]
CSRF = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class Recruiter(HttpUser):
    wait_time = between(1, 3)

    def on_start(self) -> None:
        page = self.client.get("/accounts/login/", name="login form").text
        token = CSRF.search(page)
        self.client.post(
            "/accounts/login/",
            {
                "login": os.environ["LOCUST_EMAIL"],
                "password": os.environ["LOCUST_PASSWORD"],
                "csrfmiddlewaretoken": token.group(1) if token else "",
            },
            headers={"Referer": f"{self.host}/accounts/login/"},
            name="login",
        )

    @task(5)
    def search(self) -> None:
        self.client.get(
            "/candidates/",
            params={"q": random.choice(QUERIES), "mode": "hybrid"},
            headers={"HX-Request": "true", "HX-Target": "search-results"},
            name="search",
        )

    @task(1)
    def list_candidates(self) -> None:
        self.client.get("/candidates/?min_years=3", name="candidates")
