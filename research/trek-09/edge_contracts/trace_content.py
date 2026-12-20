"""Canonical event bytes and public trace redaction shared by producers and consumers."""
import hashlib
import json
import os
import re

MAX_CONTENT = 16384


def artifact(value):
    """Canonical trace receipt shared by the task ledger and exchange writers."""
    raw = encoded(value)
    meta = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "encoding": "canonical-json-utf8"}
    if os.getenv("EDGE_TRACE_CONTENT", "redacted") != "redacted":
        return {**meta, "mode": "metadata"}
    clean = sanitized(value)
    content = encoded(clean)
    if len(content) > MAX_CONTENT:
        return {**meta, "mode": "redacted", "truncated": True,
                "preview": content[:MAX_CONTENT].decode("utf-8", "ignore")}
    return {**meta, "mode": "redacted", "truncated": False, "content": clean}


SECRET = r"(?:password|passwd|secret|access[_-]?token|refresh[_-]?token|api[_-]?key|authorization|credential|cookie|private[_-]?key|token)"


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",",":")).encode()


def clean_text(value):
    value = re.sub(r"(?i)\bBearer\s+[\w./+=-]+", "Bearer [REDACTED]", value)
    value = re.sub(r"(?i)\b(?:sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9]{12,})", "[REDACTED]", value)
    value = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1[REDACTED]@", value)
    return re.sub(r"""(?i)(?<![\w-])(["']?[\w-]{0,64}""" + SECRET +
                  r"""["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;&}]+)""",
                  r'\1"[REDACTED]"', value)


def sanitized(value):
    if isinstance(value,dict):
        return {k:("[REDACTED]" if re.search(SECRET,k,re.I) else sanitized(v)) for k,v in value.items()}
    if isinstance(value,list):
        return [sanitized(v) for v in value]
    if isinstance(value,str):
        # Ollama's user message and response may themselves contain serialized JSON.
        if value.lstrip().startswith(("{","[")):
            try:
                nested=json.loads(value)
                return json.dumps(sanitized(nested),ensure_ascii=False)
            except (ValueError, RecursionError):
                pass
        return clean_text(value)
    return value
