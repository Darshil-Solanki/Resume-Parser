"""Pipeline error taxonomy. Permanent errors reject the document; transient ones retry."""

from enum import StrEnum


class ErrorCode(StrEnum):
    # intake / validation (permanent)
    UNSUPPORTED_TYPE = "unsupported_type"
    TYPE_MISMATCH = "type_mismatch"
    TOO_LARGE = "too_large"
    EMPTY_FILE = "empty_file"
    ENCRYPTED_PDF = "encrypted_pdf"
    TOO_MANY_PAGES = "too_many_pages"
    CORRUPT_FILE = "corrupt_file"
    ARCHIVE_BOMB = "archive_bomb"
    MALWARE_DETECTED = "malware_detected"
    NO_TEXT = "no_text"
    SUPPRESSED = "suppressed"
    # transient
    SCANNER_UNAVAILABLE = "scanner_unavailable"
    EXTRACTION_TIMEOUT = "extraction_timeout"
    STORAGE_UNAVAILABLE = "storage_unavailable"
    LLM_UNAVAILABLE = "llm_unavailable"
    INDEX_UNAVAILABLE = "index_unavailable"
    # terminal after retries
    MAX_RETRIES_EXCEEDED = "max_retries_exceeded"
    INTERNAL_ERROR = "internal_error"


ERROR_MESSAGES = {
    ErrorCode.UNSUPPORTED_TYPE: "File type is not supported (PDF, DOCX, DOC, RTF, ODT, TXT).",
    ErrorCode.TYPE_MISMATCH: "File contents do not match its extension.",
    ErrorCode.TOO_LARGE: "File exceeds the size limit.",
    ErrorCode.EMPTY_FILE: "File is empty.",
    ErrorCode.ENCRYPTED_PDF: "PDF is password-protected.",
    ErrorCode.TOO_MANY_PAGES: "Document has too many pages for a resume.",
    ErrorCode.CORRUPT_FILE: "File is corrupt or unreadable.",
    ErrorCode.ARCHIVE_BOMB: "File expands to an unsafe size.",
    ErrorCode.MALWARE_DETECTED: "Malware scanner flagged this file.",
    ErrorCode.NO_TEXT: "No extractable text (scanned image?).",
    ErrorCode.SUPPRESSED: "Candidate asked to be erased; re-ingestion is blocked.",
    ErrorCode.MAX_RETRIES_EXCEEDED: "Processing kept failing; an admin can retry.",
}


class PipelineError(Exception):
    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else str(code))
        self.code = code
        self.detail = detail[:500]


class PermanentError(PipelineError):
    """The input is bad; retrying cannot help."""


class TransientError(PipelineError):
    """A dependency failed; retry with backoff."""
