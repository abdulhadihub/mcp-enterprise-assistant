"""Redaction helpers for spans and audit records."""

from __future__ import annotations

import re
from typing import Any

SENSITIVE_KEY = re.compile(
    r"(pass(word)?|secret|token|authorization|api[_-]?key|credential|cookie|session)",
    re.IGNORECASE,
)
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
MAX_STRING = 500
MAX_ITEMS = 50


def _redact_string(value: str, redact_pii: bool, max_length: int) -> str:
    text = value
    if redact_pii:
        text = EMAIL.sub("[email]", text)
    if len(text) > max_length:
        text = text[:max_length].rstrip() + "...[truncated]"
    return text


def redact(value: Any, *, redact_pii: bool = True, max_length: int = MAX_STRING) -> Any:
    """Return a JSON-safe copy with sensitive keys and PII removed."""

    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                result["__truncated__"] = True
                break
            key_text = str(key)
            if SENSITIVE_KEY.search(key_text):
                result[key_text] = "[redacted]"
            else:
                result[key_text] = redact(
                    item, redact_pii=redact_pii, max_length=max_length
                )
        return result
    if isinstance(value, (list, tuple)):
        items = [
            redact(item, redact_pii=redact_pii, max_length=max_length)
            for item in list(value)[:MAX_ITEMS]
        ]
        if len(value) > MAX_ITEMS:
            items.append("...[truncated]")
        return items
    if isinstance(value, str):
        return _redact_string(value, redact_pii, max_length)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _redact_string(str(value), redact_pii, max_length)
