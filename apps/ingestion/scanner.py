"""Malware scanning via clamd's INSTREAM protocol. No host configured = scanning skipped."""

import socket
import struct
from dataclasses import dataclass

from django.conf import settings

from apps.ingestion.errors import ErrorCode, TransientError


@dataclass(frozen=True)
class ScanResult:
    scanned: bool
    clean: bool
    signature: str = ""


def scan_bytes(data: bytes) -> ScanResult:
    if not settings.CLAMD_HOST:
        return ScanResult(scanned=False, clean=True)
    try:
        with socket.create_connection((settings.CLAMD_HOST, settings.CLAMD_PORT), timeout=30) as s:
            s.sendall(b"zINSTREAM\0")
            for i in range(0, len(data), 65536):
                chunk = data[i : i + 65536]
                s.sendall(struct.pack("!L", len(chunk)) + chunk)
            s.sendall(struct.pack("!L", 0))
            reply = s.recv(4096).decode(errors="replace").strip("\0\n ")
    except OSError as exc:
        raise TransientError(ErrorCode.SCANNER_UNAVAILABLE, str(exc)) from exc
    if reply.endswith("OK"):
        return ScanResult(scanned=True, clean=True)
    if reply.endswith("FOUND"):
        return ScanResult(scanned=True, clean=False, signature=reply.split(":", 1)[-1][:-6].strip())
    raise TransientError(ErrorCode.SCANNER_UNAVAILABLE, reply[:200])
