"""Deliver a forwarded e-mail locally, without Cloudflare: builds the message and sends it
through the same path as the signed webhook (or, with --via-webhook, through the HTTP
endpoint itself with a valid HMAC signature)."""

import base64
import json
import mimetypes
import time
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.integrations.inbound import Envelope, receive, sign

PASS = {"spf": "pass", "dkim": "pass", "dmarc": "pass"}


class Command(BaseCommand):
    help = "Simulate a forwarded e-mail with resume attachments to an inbound mailbox address."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--to", required=True, help="Mailbox address (Settings -> Email)")
        parser.add_argument("--from", dest="sender", default="recruiter@example.com")
        parser.add_argument("--subject", default="Candidate resume")
        parser.add_argument("--fail-auth", action="store_true", help="SPF/DKIM/DMARC fail")
        parser.add_argument(
            "--via-webhook",
            metavar="BASE_URL",
            help="POST to <BASE_URL>/integrations/inbound/cloudflare with a signed payload "
            "(needs INBOUND_WEBHOOK_SECRET), e.g. http://127.0.0.1:8000",
        )
        parser.add_argument("files", nargs="+", help="Resume files to attach")

    def handle(self, *args: Any, **opts: Any) -> None:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = opts["sender"], opts["to"], opts["subject"]
        msg["Message-ID"] = f"<{uuid.uuid4()}@simulated.local>"
        msg.set_content("Please find the resume attached.")
        for name in opts["files"]:
            path = Path(name)
            if not path.is_file():
                raise CommandError(f"Not a file: {path}")
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            maintype, subtype = ctype.split("/", 1)
            msg.add_attachment(
                path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name
            )
        auth = {k: "fail" for k in PASS} if opts["fail_auth"] else PASS
        raw = msg.as_bytes()
        if opts["via_webhook"]:
            self._post(opts["via_webhook"], opts, raw, auth, msg["Message-ID"])
            return
        with transaction.atomic():
            record = receive(
                Envelope(
                    to=opts["to"],
                    from_addr=opts["sender"],
                    message_id=msg["Message-ID"],
                    raw=raw,
                    auth=auth,
                )
            )
        if record is None:
            raise CommandError(
                f"No mailbox for {opts['to']} (domain must be {settings.INBOUND_EMAIL_DOMAIN})."
            )
        self.stdout.write(
            self.style.SUCCESS(f"Delivered message {record.pk}; processing is queued.")
        )

    def _post(self, base: str, opts: dict, raw: bytes, auth: dict, message_id: str) -> None:
        import urllib.request

        if not settings.INBOUND_WEBHOOK_SECRET:
            raise CommandError("Set INBOUND_WEBHOOK_SECRET to sign the webhook request.")
        body = json.dumps(
            {
                "to": opts["to"],
                "from": opts["sender"],
                "message_id": message_id,
                "raw": base64.b64encode(raw).decode(),
                "auth": auth,
            }
        ).encode()
        ts = str(int(time.time()))
        req = urllib.request.Request(  # noqa: S310  # nosec B310
            base.rstrip("/") + "/integrations/inbound/cloudflare",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Timestamp": ts,
                "X-Signature": sign(body, ts, settings.INBOUND_WEBHOOK_SECRET),
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310  # nosec B310
            self.stdout.write(f"HTTP {resp.status}: {resp.read().decode()}")
