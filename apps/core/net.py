"""Client IP resolution behind a reverse proxy.

``TRUSTED_PROXY_COUNT`` (0 in development, 1 behind nginx) says how many proxies append to
``X-Forwarded-For``. The client is the entry that many hops from the right; anything further
left was supplied by the client and is ignored, so it cannot be spoofed.
"""

import ipaddress
from typing import Any

from django.conf import settings


def client_ip(request: Any) -> str | None:
    count = getattr(settings, "TRUSTED_PROXY_COUNT", 0)
    ip: str | None = None
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if count > 0 and xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if len(parts) >= count:
            ip = parts[-count]
    ip = ip or request.META.get("REMOTE_ADDR")
    try:
        return str(ipaddress.ip_address(ip)) if ip else None
    except ValueError:
        return None
