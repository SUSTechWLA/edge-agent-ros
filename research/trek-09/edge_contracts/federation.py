"""SDD-113 AC-6. Narrow delegation of observation summaries, never commands."""
from hashlib import sha256
import json

from .events import identifier


SERVICE = "task.delegate"
SCHEMA = "contract/task.delegate@1"
SUMMARY = "observation.summary.v1"
OUTCOMES = ("verified", "failed", "unknown", "conflict")
FIELDS = ("task_id", "trace_id", "operation_id", "request_id", "parent_event_id")
MAX_BYTES = 32768
MAX_LIFETIME_MS = 86_400_000


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(obj):
    return sha256(encode(obj)).hexdigest()


def delegation(*, task_id, trace_id, operation_id, request_id, parent_event_id,
               expires_at_ms, observations):
    return validate({"schema": SCHEMA, "capability": SUMMARY, "task_id": task_id, "trace_id": trace_id,
                     "operation_id": operation_id, "request_id": request_id, "parent_event_id": parent_event_id,
                     "expires_at_ms": expires_at_ms, "observations": observations})


def validate(request):
    if (type(request) is not dict or set(request) != {*FIELDS, "schema", "capability", "expires_at_ms", "observations"}
            or request["schema"] != SCHEMA or request["capability"] != SUMMARY
            or type(request["expires_at_ms"]) is not int or not 0 < request["expires_at_ms"] < 2**63
            or type(request["observations"]) is not list or not 1 <= len(request["observations"]) <= 64):
        raise ValueError("delegation.invalid_request")
    for field in FIELDS:
        identifier(request[field], field)
    seen = set()
    for row in request["observations"]:
        if (type(row) is not dict or set(row) != {"evidence_ref", "outcome"}
                or row["outcome"] not in OUTCOMES):
            raise ValueError("delegation.invalid_observation")
        identifier(row["evidence_ref"], "evidence_ref")
        if row["evidence_ref"] in seen:
            raise ValueError("delegation.duplicate_evidence")
        seen.add(row["evidence_ref"])
    encoded = encode(request)
    if len(encoded) > MAX_BYTES:
        raise ValueError("delegation.too_large")
    return json.loads(encoded)


def verify_summary(request, result):
    """Origin-side independent count from the original immutable observation rows."""
    if type(result) is not dict or set(result) != {"counts", "needs_review"}:
        return False
    rows = request["observations"]
    counts = {k: sum(r["outcome"] == k for r in rows) for k in OUTCOMES}
    expected = {"counts": counts, "needs_review": counts["verified"] != len(rows)}
    return encode(expected) == encode(result)
