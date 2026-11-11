"""File type allowlist: the extension AND the libmagic-sniffed MIME type must agree."""

import os
import re
import unicodedata
from dataclasses import dataclass

import magic

from apps.ingestion.errors import ErrorCode, PermanentError


@dataclass(frozen=True)
class FileKind:
    kind: str  # pdf | docx | doc | rtf | odt | txt
    mime: str


_ALLOWED: dict[str, tuple[str, set[str]]] = {
    ".pdf": ("pdf", {"application/pdf"}),
    ".docx": (
        "docx",
        {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/zip",
            "application/octet-stream",
        },
    ),
    ".doc": ("doc", {"application/msword", "application/vnd.ms-office", "application/CDFV2"}),
    ".rtf": ("rtf", {"text/rtf", "application/rtf"}),
    ".odt": ("odt", {"application/vnd.oasis.opendocument.text", "application/zip"}),
    ".txt": ("txt", {"text/plain"}),
}

SUPPORTED_EXTENSIONS = tuple(_ALLOWED)


def sanitize_filename(name: str) -> str:
    name = unicodedata.normalize("NFKC", os.path.basename(name or "")).strip()
    name = re.sub(r"[^\w.\- ()]+", "_", name)[:200].strip("._ ")
    return name or "document"


def detect(filename: str, head: bytes) -> FileKind:
    ext = os.path.splitext(filename.lower())[1]
    if ext not in _ALLOWED:
        raise PermanentError(ErrorCode.UNSUPPORTED_TYPE, ext or "no extension")
    kind, mimes = _ALLOWED[ext]
    sniffed = magic.from_buffer(head, mime=True)
    if sniffed not in mimes:
        raise PermanentError(ErrorCode.TYPE_MISMATCH, f"{ext} sniffed as {sniffed}")
    canonical = {
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "odt": "application/vnd.oasis.opendocument.text",
        "rtf": "application/rtf",
    }.get(kind, sniffed)
    return FileKind(kind=kind, mime=canonical)
