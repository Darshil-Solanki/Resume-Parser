import time

from django.core.management.base import BaseCommand
from django.utils.text import slugify

from apps.accounts.models import Organization
from apps.search.seeding import seed


class Command(BaseCommand):
    help = "Create N synthetic candidates in an org (for load tests and demos). Fictional data."

    def add_arguments(self, parser):  # type: ignore[no-untyped-def]
        parser.add_argument("--org", default="Synthetic Demo")
        parser.add_argument("--candidates", type=int, default=1000)
        parser.add_argument("--seed", type=int, default=7)
        parser.add_argument("--no-vectors", action="store_true")

    def handle(self, *args, **o):  # type: ignore[no-untyped-def]
        org, _ = Organization.objects.get_or_create(
            slug=slugify(o["org"]), defaults={"name": o["org"]}
        )
        start = time.monotonic()
        rows = seed(org, o["candidates"], o["seed"], index_vectors=not o["no_vectors"])
        self.stdout.write(
            f"Seeded {len(rows)} candidates into {org.name} in {time.monotonic() - start:.1f}s"
        )
