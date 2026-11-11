from django.core.management.base import BaseCommand

from apps.core import crypto
from apps.documents.models import Document
from apps.integrations.models import InboundMessage


class Command(BaseCommand):
    help = (
        "Re-wrap every document/inbound DEK under DOCUMENT_ACTIVE_KEK. Add the new key to "
        "DOCUMENT_KEKS and make it active first; remove the old key only after this "
        "reports 0 remaining."
    )

    def handle(self, *args, **options):  # type: ignore[no-untyped-def]
        active = crypto.active_key_id()
        done = 0
        for d in Document.objects.unscoped().exclude(key_id=active).exclude(wrapped_dek=""):
            wrapped, key_id = crypto.rewrap_dek(d.wrapped_dek, key_id=d.key_id, aad=str(d.pk))
            Document.objects.unscoped().filter(pk=d.pk).update(wrapped_dek=wrapped, key_id=key_id)
            done += 1
        for m in (
            InboundMessage.objects.unscoped().exclude(raw_key_id=active).exclude(raw_wrapped_dek="")
        ):
            wrapped, key_id = crypto.rewrap_dek(
                m.raw_wrapped_dek, key_id=m.raw_key_id, aad=f"inbound:{m.pk}"
            )
            InboundMessage.objects.unscoped().filter(pk=m.pk).update(
                raw_wrapped_dek=wrapped, raw_key_id=key_id
            )
            done += 1
        remaining = (
            Document.objects.unscoped().exclude(key_id=active).exclude(wrapped_dek="").count()
        )
        self.stdout.write(f"Re-wrapped {done} data keys; {remaining} remaining on old keys.")
