"""Shared SENTRY errors and state labels."""
from __future__ import annotations


class SentryError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


STATE_PROTECTED = "protected"
STATE_ACTIVE = "active"
STATE_DEGRADED = "degraded"
STATE_UNSUPPORTED = "unsupported"
STATE_FAILED = "failed"
STATE_ISOLATED = "isolated"
