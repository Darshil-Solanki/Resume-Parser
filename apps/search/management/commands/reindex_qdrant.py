from django.core.management.base import BaseCommand

from apps.search.vector import get_repository


class Command(BaseCommand):
    help = (
        "Rebuild the vector index from the database (the source of truth). Qdrant: blue/green "
        "into candidate_chunks_vN+1, then repoint the alias. SQLite backend: rebuild in place."
    )

    def add_arguments(self, parser):  # type: ignore[no-untyped-def]
        parser.add_argument("--keep-old", action="store_true", help="Qdrant: keep old collection")

    def handle(self, *args, **o):  # type: ignore[no-untyped-def]
        self.stdout.write(get_repository().rebuild(keep_old=o["keep_old"]))
