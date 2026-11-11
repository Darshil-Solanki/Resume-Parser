import base64
import binascii
import json

from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.integrations.inbound import (
    Envelope,
    NonceStoreUnavailable,
    WebhookAuthError,
    claim_nonce,
    receive,
    verify_signature,
)


@csrf_exempt  # authenticated by HMAC signature instead of a session
@require_POST
def cloudflare_inbound(request: HttpRequest) -> JsonResponse:
    """Signed webhook from infra/cloudflare-worker. Responds fast; processing is async."""
    if int(request.META.get("CONTENT_LENGTH") or 0) > settings.INBOUND_MAX_BODY_BYTES:
        return JsonResponse({"error": "too_large"}, status=413)
    body = request.body
    try:
        verify_signature(
            body, request.headers.get("X-Timestamp", ""), request.headers.get("X-Signature", "")
        )
    except WebhookAuthError as exc:
        return JsonResponse({"error": str(exc)}, status=401)
    try:
        payload = json.loads(body)
        raw = base64.b64decode(payload["raw"], validate=True)
        env = Envelope(
            to=str(payload["to"]),
            from_addr=str(payload["from"]),
            message_id=str(payload["message_id"]),
            raw=raw,
            auth={k: str(v) for k, v in (payload.get("auth") or {}).items()},
        )
    except (ValueError, KeyError, TypeError, binascii.Error):
        return JsonResponse({"error": "bad_payload"}, status=400)
    try:
        fresh = claim_nonce(env.message_id)
    except NonceStoreUnavailable:
        return JsonResponse({"error": "try_again"}, status=503)
    if not fresh:
        return JsonResponse({"status": "duplicate"}, status=200)
    record = receive(env)
    # Unknown addresses get the same 202 so the endpoint can't be used to probe tokens.
    return JsonResponse(
        {"status": "accepted", "id": str(record.pk) if record else None}, status=202
    )
