from django.core.management.base import BaseCommand, CommandError

from apps.compliance.services import verify_all_chains, verify_chain


class Command(BaseCommand):
    help = "Verify the integrity of audit hash chains (all chains, or one with --chain)."

    def add_arguments(self, parser):  # type: ignore[no-untyped-def]
        parser.add_argument("--chain", help="Chain key (organization id or 'system').")

    def handle(self, *args, **options):  # type: ignore[no-untyped-def]
        results = [verify_chain(options["chain"])] if options["chain"] else verify_all_chains()
        failed = [r for r in results if not r.ok]
        for r in results:
            status = "OK" if r.ok else f"FAILED at seq {r.first_bad_seq}: {r.reason}"
            self.stdout.write(f"{r.chain_key}: {r.events_checked} events, {status}")
        if failed:
            raise CommandError(f"{len(failed)} chain(s) failed verification")
