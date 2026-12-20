"""One bounded upstream exchange; this helper gets request data through stdin only."""
import http.client
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

CLOUD_ENDPOINTS = {
    "deepseek": ("https://api.deepseek.com/chat/completions", "/run/secrets/deepseek-api-key", "bearer"),
    "anthropic": ("https://api.anthropic.com/v1/messages", "/run/secrets/anthropic-api-key", "anthropic"),
    "openai": ("https://api.openai.com/v1/chat/completions", "/run/secrets/openai-api-key", "bearer"),
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "/run/secrets/gemini-api-key",
        "bearer",
    ),
}
MAX_REPLY = 256 * 1024


def _unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate field")
        result[name] = value
    return result


def fetch(url, body, headers, *, strict_reply=False):
    target = urlsplit(url)
    connection_class = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    connection = connection_class(target.hostname, target.port, timeout=75)
    try:
        connection.request("POST", target.path, body=json.dumps(body, allow_nan=False).encode(), headers=headers)
        reply = connection.getresponse()
        status = reply.status
        if status != 200:
            # Avoid returning upstream error bodies or following redirects with authorization.
            code = {401: "auth_failed", 403: "forbidden", 402: "balance", 429: "rate_limit",
                    408: "timeout", 504: "timeout", 529: "rate_limit"}.get(status, "upstream_status")
            return {"error": code, "upstream_status": status}
        raw = reply.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            return {"error": "reply_too_large"}
        return {"reply": json.loads(raw, object_pairs_hook=_unique_fields if strict_reply else None)}
    finally:
        connection.close()


def _read_secret(secret_path):
    with Path(secret_path).open("rb") as handle:
        key = handle.read(513).strip().decode("ascii")
    if not 1 <= len(key) <= 510 or any(ord(ch) < 33 or ord(ch) > 126 for ch in key):
        raise ValueError("key")
    return key


def exchange(provider, path, body):
    headers = {"Content-Type": "application/json"}
    if provider in CLOUD_ENDPOINTS:
        url, secret_path, auth_style = CLOUD_ENDPOINTS[provider]
        try:
            key = _read_secret(secret_path)
        except (OSError, ValueError):
            return {"error": "key_unavailable"}
        if auth_style == "anthropic":
            headers["x-api-key"] = key
            headers["anthropic-version"] = "2023-06-01"
        else:
            headers["Authorization"] = "Bearer " + key
    elif provider == "llamacpp" and path in ("/api/chat", "/api/generate"):
        # Match the entire trusted origin. No userinfo, suffix, path, proxy or redirect.
        local = os.getenv("EDGE_MODEL_LOCAL_URL", "")
        match = re.fullmatch(r"http://(?:model:11434|127\.0\.0\.1:([1-9][0-9]{0,4}))", local)
        if not match or (match[1] and int(match[1]) > 65535):
            return {"error": "local_url_invalid"}
        url = local + "/v1/chat/completions"
    elif provider == "ollama" and path in ("/api/chat", "/api/generate"):
        local = os.getenv("EDGE_MODEL_LOCAL_URL", "http://model:11434")
        target = urlsplit(local)
        if (target.scheme not in ("http", "https") or not target.hostname or target.username is not None
                or target.password is not None or target.query or target.fragment or target.path not in ("", "/")):
            return {"error": "local_url_invalid"}
        url = local.rstrip("/") + path
    else:
        return {"error": "route_invalid"}
    try:
        if provider == "llamacpp":
            return fetch(url, body, headers, strict_reply=True)
        return fetch(url, body, headers)
    except TimeoutError:
        return {"error": "timeout"}
    except (OSError, http.client.HTTPException):
        return {"error": "upstream_unavailable"}
    except (ValueError, UnicodeError, RecursionError):
        return {"error": "reply_invalid"}


if __name__ == "__main__":
    try:
        result = exchange(**json.load(sys.stdin))
        encoded = json.dumps(result, allow_nan=False, separators=(",", ":")).encode()
    except (ValueError, TypeError, OSError, RecursionError):
        encoded = b'{"error":"reply_invalid"}'
    sys.stdout.buffer.write(encoded)
