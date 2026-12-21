"""SDD-158. Local, advisory-only service for an already authorized model role."""
import hashlib
import json
import time

from .events import identifier
from .model_receipt import CORRELATION_HEADERS

SERVICE = "model.consult"
SCHEMA = "contract/model.consult@1"
REFERENCE = {"type": "service", "name": SERVICE, "schema_ref": SCHEMA}
REQUIRED = ("task_id", "trace_id", "request_id", "call_id")
OPTIONAL = ("operation_id", "parent_event_id", "attempt_id")


def correlation_headers(context):
    """Keep correlation on the Adapter hop. Never append it to a prompt."""
    headers = {}
    for key, header in CORRELATION_HEADERS:
        value = context.get(key)
        if value is not None:
            identifier(value, key)
            if not value.isascii():
                raise ValueError("model.non_ascii_header")
            headers[header] = value
    return headers


def digest(value):
    raw = json.dumps(value, allow_nan=False, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 32768:
        raise ValueError("model.advice_too_large")
    return hashlib.sha256(raw).hexdigest()


def check(request):
    if (type(request) is not dict or set(request) != {"schema", "role", "context", "facts", "revision", "expires_ns"}
            or request["schema"] != SCHEMA or type(request["facts"]) is not dict
            or type(request["revision"]) is not int or request["revision"] < 0
            or type(request["expires_ns"]) is not int):
        raise ValueError("model.invalid_request")
    identifier(request["role"], "role")
    context = request["context"]
    if type(context) is not dict or not set(REQUIRED) <= context.keys() <= set(REQUIRED + OPTIONAL):
        raise ValueError("model.invalid_context")
    for name, value in context.items():
        identifier(value, name)
    remaining = request["expires_ns"] - time.monotonic_ns()
    if not 0 < remaining <= 60_000_000_000:
        raise ValueError("model.expired")
    return digest(request)


def request(role, context, facts, *, revision, timeout_ms):
    """In-process deadline only. No host clock is exported to a remote peer."""
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= 60_000:
        raise ValueError("model.invalid_timeout")
    body = dict(schema=SCHEMA, role=role, context=dict(context), facts=facts, revision=revision,
                expires_ns=time.monotonic_ns() + timeout_ms * 1_000_000)
    check(body)
    return body


def accept(request, reply, *, revision, active):
    """The consumer supplies the *current* revision and ownership state."""
    identity = check(request)
    if (active is not True or type(revision) is not int or revision != request["revision"]
            or type(reply) is not dict or set(reply) != {"schema", "request_sha256", "proposal"}
            or reply["schema"] != SCHEMA or reply["request_sha256"] != identity
            or type(reply["proposal"]) is not dict):
        raise ValueError("model.stale_or_unbound")
    digest(reply)
    return reply["proposal"]
