from django.core.management.base import BaseCommand

from apps.taxonomy.services import load_seed


class Command(BaseCommand):
    help = "Load or refresh the curated skill taxonomy (idempotent)."

    def handle(self, *args, **options):  # type: ignore[no-untyped-def]
        skills, relations = load_seed()
        self.stdout.write(f"Loaded {skills} skills and {relations} relations.")
