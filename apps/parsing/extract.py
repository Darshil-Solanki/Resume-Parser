"""Deep validation and text extraction.

Runs in the Celery worker (``extract`` queue). Untrusted files are handled with size, page and
zip-ratio limits, timeouts and a subprocess for LibreOffice; the worker's systemd unit adds
sandboxing (see infra/systemd/resume-worker.service). Everything here operates on bytes in
memory or in a private temp dir.
"""

import hashlib
import io
import re
import subprocess  # nosec B404 - fixed argv, no shell
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from django.conf import settings

from apps.ingestion.errors import ErrorCode, PermanentError, TransientError

MAX_ZIP_UNCOMPRESSED = 50 * 1024 * 1024
MAX_ZIP_ENTRIES = 1000
MAX_ZIP_RATIO = 100
MIN_CHARS_PER_PAGE = 80
TINY_FONT_PT = 2.0


@dataclass
class Extraction:
    text: str
    page_count: int
    method: str
    page_spans: list[dict[str, int]] = field(default_factory=list)
    flags: dict[str, object] = field(default_factory=dict)
    hidden_text: str = ""


# --- validation ------------------------------------------------------------------------------


def validate_archive(data: bytes) -> None:
    """Zip-bomb guard for DOCX/ODT containers."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        raise PermanentError(ErrorCode.CORRUPT_FILE, "bad zip container") from exc
    if len(infos) > MAX_ZIP_ENTRIES:
        raise PermanentError(ErrorCode.ARCHIVE_BOMB, f"{len(infos)} entries")
    total = sum(i.file_size for i in infos)
    if total > MAX_ZIP_UNCOMPRESSED:
        raise PermanentError(ErrorCode.ARCHIVE_BOMB, f"{total} bytes uncompressed")
    compressed = sum(i.compress_size for i in infos) or 1
    if total / compressed > MAX_ZIP_RATIO:
        raise PermanentError(ErrorCode.ARCHIVE_BOMB, f"ratio {total / compressed:.0f}")


def validate_pdf(data: bytes) -> dict[str, object]:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PermanentError(ErrorCode.CORRUPT_FILE, "unreadable PDF") from exc
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            raise PermanentError(ErrorCode.ENCRYPTED_PDF)
        if doc.page_count == 0:
            raise PermanentError(ErrorCode.CORRUPT_FILE, "no pages")
        if doc.page_count > settings.PDF_MAX_PAGES:
            raise PermanentError(ErrorCode.TOO_MANY_PAGES, str(doc.page_count))
        flags: dict[str, object] = {}
        if b"/JavaScript" in data or b"/JS " in data or b"/JS(" in data:
            flags["pdf_javascript"] = True
        if doc.embfile_count():
            flags["pdf_embedded_files"] = doc.embfile_count()
        return flags


def validate(kind: str, data: bytes) -> dict[str, object]:
    if not data:
        raise PermanentError(ErrorCode.EMPTY_FILE)
    if kind == "pdf":
        return validate_pdf(data)
    if kind in {"docx", "odt"}:
        validate_archive(data)
    return {}


# --- extraction -------------------------------------------------------------------------------


def _is_hidden_span(span: dict, page_rect: pymupdf.Rect) -> bool:
    if span.get("size", 12) < TINY_FONT_PT:
        return True
    if span.get("color") == 0xFFFFFF:  # white text (on the usual white background)
        return True
    return not pymupdf.Rect(span["bbox"]).intersects(page_rect)


def extract_pdf(data: bytes, method: str = "pymupdf") -> Extraction:
    parts: list[str] = []
    spans: list[dict[str, int]] = []
    hidden: list[str] = []
    offset = 0
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PermanentError(ErrorCode.CORRUPT_FILE, "unreadable PDF") from exc
    with doc:
        for i in range(doc.page_count):
            page = doc[i]
            i += 1
            visible_blocks: list[str] = []
            # sort=True orders blocks top-left to bottom-right, which handles 2-column layouts
            for block in page.get_text("dict", sort=True)["blocks"]:
                for line in block.get("lines", []):
                    visible: list[str] = []
                    invisible: list[str] = []
                    for span in line["spans"]:
                        (invisible if _is_hidden_span(span, page.rect) else visible).append(
                            span["text"]
                        )
                    if visible:
                        visible_blocks.append("".join(visible))
                    if invisible:
                        hidden.append("".join(invisible))
                visible_blocks.append("")
            page_text = normalize_text("\n".join(visible_blocks))
            spans.append({"page": i, "start": offset, "end": offset + len(page_text)})
            parts.append(page_text)
            offset += len(page_text) + 2
        page_count = doc.page_count
    text = "\n\n".join(parts)
    hidden_text = normalize_text(" ".join(hidden))
    flags: dict[str, object] = {}
    if hidden_text.strip():
        flags["hidden_text"] = True
    if len(text.strip()) < MIN_CHARS_PER_PAGE * max(page_count, 1) / 2:
        flags["low_text_density"] = True
    return Extraction(text, page_count, method, spans, flags, hidden_text)


def extract_docx(data: bytes) -> Extraction:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise PermanentError(ErrorCode.CORRUPT_FILE, "unreadable DOCX") from exc
    lines: list[str] = []
    hidden: list[str] = []
    for para in document.paragraphs:
        visible: list[str] = []
        for run in para.runs:
            (hidden if run.font.hidden else visible).append(run.text)
        lines.append("".join(visible) if para.runs else para.text)
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            lines.append(" | ".join(dict.fromkeys(c for c in cells if c)))
    text = normalize_text("\n".join(lines))
    flags: dict[str, object] = {"hidden_text": True} if "".join(hidden).strip() else {}
    return Extraction(
        text, 1, "docx", [{"page": 1, "start": 0, "end": len(text)}], flags, " ".join(hidden)
    )


def extract_plaintext(data: bytes) -> Extraction:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = normalize_text(data.decode(encoding))
            break
        except UnicodeDecodeError:
            continue
    return Extraction(text, 1, "plaintext", [{"page": 1, "start": 0, "end": len(text)}])


def convert_with_libreoffice(data: bytes, suffix: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="ri-lo-") as tmp:
        src = Path(tmp) / f"input{suffix}"
        src.write_bytes(data)
        argv = [
            settings.LIBREOFFICE_BINARY,
            f"-env:UserInstallation=file://{tmp}/profile",
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--convert-to",
            "pdf",
            "--outdir",
            tmp,
            str(src),
        ]
        try:
            subprocess.run(  # noqa: S603
                argv,
                check=True,
                capture_output=True,  # nosec B603
                timeout=settings.EXTRACTION_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise TransientError(ErrorCode.EXTRACTION_TIMEOUT, "libreoffice timed out") from exc
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            raise PermanentError(ErrorCode.CORRUPT_FILE, "conversion failed") from exc
        out = Path(tmp) / "input.pdf"
        if not out.exists():
            raise PermanentError(ErrorCode.CORRUPT_FILE, "conversion produced no output")
        return out.read_bytes()


def ocr_available() -> bool:
    import shutil

    return bool(settings.OCR_ENABLED) and shutil.which("ocrmypdf") is not None


def ocr_pdf(data: bytes) -> bytes:
    """Add a text layer to image-only pages (ocrmypdf + Tesseract, local, no network)."""
    with tempfile.TemporaryDirectory(prefix="ri-ocr-") as tmp:
        src, out = Path(tmp) / "in.pdf", Path(tmp) / "out.pdf"
        src.write_bytes(data)
        argv = [
            "ocrmypdf",
            "--skip-text",
            "--quiet",
            "-l",
            settings.OCR_LANGUAGES,
            str(src),
            str(out),
        ]
        try:
            subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
                argv,
                check=True,
                capture_output=True,
                timeout=settings.EXTRACTION_TIMEOUT_SECONDS * 3,
            )
        except subprocess.TimeoutExpired as exc:
            raise TransientError(ErrorCode.EXTRACTION_TIMEOUT, "ocr timed out") from exc
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            raise PermanentError(ErrorCode.NO_TEXT, "ocr failed") from exc
        return out.read_bytes()


def extract(kind: str, data: bytes) -> Extraction:
    if kind == "pdf":
        result = extract_pdf(data)
        if result.flags.get("low_text_density") and ocr_available():
            ocr_result = extract_pdf(ocr_pdf(data), method="ocr")
            if len(ocr_result.text) > len(result.text):
                ocr_result.flags["ocr_applied"] = True
                ocr_result.flags.pop("low_text_density", None)
                if result.flags.get("hidden_text"):
                    ocr_result.flags["hidden_text"] = True
                result = ocr_result
    elif kind == "docx":
        result = extract_docx(data)
    elif kind == "txt":
        result = extract_plaintext(data)
    elif kind in {"doc", "rtf", "odt"}:
        result = extract_pdf(convert_with_libreoffice(data, f".{kind}"), method="libreoffice")
    else:
        raise PermanentError(ErrorCode.UNSUPPORTED_TYPE, kind)
    if not result.text.strip():
        raise PermanentError(ErrorCode.NO_TEXT)
    result.flags.setdefault("language", detect_language(result.text))
    return result


# --- text utilities ---------------------------------------------------------------------------

_SOFT_HYPHEN_BREAK = re.compile(r"(\w)-\n(\w)")
_SPACES = re.compile("[ \t\u00a0]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("­", "").replace("\x00", "")
    text = _SOFT_HYPHEN_BREAK.sub(r"\1\2", text)
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


_EN_STOPWORDS = {"the", "and", "of", "to", "in", "for", "with", "on", "a", "at", "as", "by", "is"}


def detect_language(text: str) -> str:
    words = re.findall(r"[a-zA-Z]+", text.lower())[:2000]
    if len(words) < 20:
        return "unknown"
    ratio = sum(w in _EN_STOPWORDS for w in words) / len(words)
    return "en" if ratio > 0.04 else "other"


# SimHash is noisy on short resumes; it only pre-filters candidates for a fuzzy-ratio check.
SIMHASH_PREFILTER_DISTANCE = 10


def simhash(text: str, bits: int = 64) -> int:
    """64-bit SimHash over word 3-shingles (near-duplicate detection). Returned signed so it
    fits a Postgres BIGINT."""
    words = re.findall(r"\w+", text.lower())
    shingles = [" ".join(words[i : i + 3]) for i in range(max(len(words) - 2, 1))]
    weights = [0] * bits
    for sh in shingles:
        h = int.from_bytes(hashlib.blake2b(sh.encode(), digest_size=8).digest(), "big")
        for b in range(bits):
            weights[b] += 1 if h >> b & 1 else -1
    value = sum(1 << b for b in range(bits) if weights[b] > 0)
    return value - (1 << 64) if value >= 1 << 63 else value


def hamming(a: int, b: int) -> int:
    return bin((a ^ b) & ((1 << 64) - 1)).count("1")
