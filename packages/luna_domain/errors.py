"""Stable error codes. Messages are safe to show: they never contain cell values."""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    # terminal data errors
    UNSUPPORTED_FORMAT = "unsupported_format"
    EMPTY_FILE = "empty_file"
    ENCODING_UNREADABLE = "encoding_unreadable"
    STRUCTURE_INVALID = "structure_invalid"
    TOO_MANY_REJECTED_ROWS = "too_many_rejected_rows"
    LIMIT_EXCEEDED = "limit_exceeded"
    COLUMN_NOT_FOUND = "column_not_found"
    ROW_CONSERVATION_FAILED = "row_conservation_failed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    EXPORT_UNAVAILABLE = "export_unavailable"
    PARITY_FAILED = "parity_failed"
    MALWARE_DETECTED = "malware_detected"
    # infrastructure errors
    SCANNER_UNAVAILABLE = "scanner_unavailable"
    RESOURCE_EXHAUSTED = "resource_exhausted"
    JOB_TIMEOUT = "job_timeout"
    JOB_CRASHED = "job_crashed"
    STORAGE_UNAVAILABLE = "storage_unavailable"
    CHECKSUM_MISMATCH = "checksum_mismatch"
    INTERNAL = "internal"
    # errors from a customer's data store
    CONNECTOR_OFF = "connector_off"
    ADDRESS_NOT_ALLOWED = "address_not_allowed"
    SOURCE_UNREACHABLE = "source_unreachable"
    SOURCE_LOGIN_FAILED = "source_login_failed"
    SOURCE_TLS_FAILED = "source_tls_failed"
    SOURCE_NOT_FOUND = "source_not_found"
    SOURCE_FAILED = "source_failed"
    # request errors
    UNAUTHENTICATED = "unauthenticated"
    FORBIDDEN = "forbidden"
    CSRF_FAILED = "csrf_failed"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    VALIDATION_FAILED = "validation_failed"
    GRAPH_INVALID = "graph_invalid"
    QUOTA_EXCEEDED = "quota_exceeded"
    CAPABILITY_EXPIRED = "capability_expired"
    POLICY_DENIED = "policy_denied"


RETRYABLE = frozenset(
    {
        ErrorCode.SCANNER_UNAVAILABLE,
        ErrorCode.JOB_CRASHED,
        ErrorCode.STORAGE_UNAVAILABLE,
        ErrorCode.CHECKSUM_MISMATCH,
        ErrorCode.INTERNAL,
        ErrorCode.SOURCE_UNREACHABLE,
    }
)


class LunaError(Exception):
    """An error whose code and message may cross any boundary."""

    def __init__(self, code: ErrorCode, message: str, *, details: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def retryable(self) -> bool:
        return self.code in RETRYABLE
