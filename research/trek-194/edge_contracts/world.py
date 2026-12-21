"""SDD-113. Typed, finite task evidence. No ROS, I/O, authority or model dependency."""
from collections import defaultdict
from hashlib import sha256
import math
import re

from .trace_content import encoded


SCHEMA = "edge.world.v1"
SERVICE = "world.observe"
VERSION = "1.0.0"
MODALITIES = frozenset(("rgb", "depth", "lidar", "odom", "semantic", "joint", "force",
                       "operator", "imu", "gnss", "audio", "thermal", "telemetry"))
FIELDS = {"entity_id", "predicate", "value", "modality", "source_id", "seq",
          "capture_ms", "ttl_ms", "confidence", "map_revision", "frame", "evidence_ref"}
OPTIONAL = {"clock_error_ms", "unit", "boot_id"}
MAX_FACTS = 64
MAX_BYTES = 16_384
MAX_TIME = 2**53-1


def label(value):
    return type(value) is str and re.fullmatch(r"[\w-][\w.:-]{0,95}", value) is not None


def integer(value, limit=MAX_TIME):
    return type(value) is int and 0 <= value <= limit


def quality(value):
    return type(value) in (float, int) and 0 <= value <= 1


def key(fact):
    return fact["entity_id"], fact["predicate"]


def check_fact(row):
    if type(row) is not dict or not FIELDS <= row.keys() <= FIELDS | OPTIONAL:
        raise ValueError("invalid_world_fields")
    for name in ("entity_id", "predicate", "source_id", "map_revision", "frame", "boot_id", "unit"):
        if name in row and not label(row[name]):
            raise ValueError("invalid_world_label")
    ref = row["evidence_ref"]
    if (type(ref) is not str or len(ref) > 160 or not all(map(label, ref.split("/")))
            or "://" in ref or type(row["modality"]) is not str or row["modality"] not in MODALITIES
            or not integer(row["seq"]) or not integer(row["capture_ms"])
            or not integer(row["ttl_ms"], 86_400_000) or not row["ttl_ms"]
            or row["capture_ms"] + row["ttl_ms"] > MAX_TIME
            or not integer(row.get("clock_error_ms", 0), 60_000) or not quality(row["confidence"])):
        raise ValueError("invalid_world_source")
    v = row["value"]
    if row["predicate"] == "operation_unknown" and type(v) is not bool:
        raise ValueError("invalid_world_operation_state")
    if not (type(v) is bool or type(v) is float and math.isfinite(v)
            or type(v) is int and abs(v) <= MAX_TIME or label(v)):
        raise ValueError("invalid_world_value")


def requirements_for(items):
    if type(items) is not list or not 1 <= len(items) <= 16:
        raise ValueError("invalid_world_requirements")
    index = {}
    for item in items:
        if (type(item) is not dict or set(item) != {"entity_id", "predicate", "modalities"}
                or not all(map(label, key(item))) or key(item) in index):
            raise ValueError("invalid_world_requirement")
        modes = item["modalities"]
        if (type(modes) is not list or not modes or not all(label(m) and m in MODALITIES for m in modes)
                or len(modes) != len(set(modes))):
            raise ValueError("invalid_world_modalities")
        index[key(item)] = sorted(modes)
    if sum(map(len, index.values())) > MAX_FACTS:
        raise ValueError("world_capacity")
    return index


def project_world(facts, *, now_ms, map_revision, frame, min_confidence=0.5, max_skew_ms=500):
    """Fuse already aligned *predicate* observations. Never average metric coordinates."""
    if (not integer(now_ms) or not label(map_revision) or not label(frame)
            or not quality(min_confidence) or not integer(max_skew_ms, 60_000)
            or type(facts) is not list or len(facts) > MAX_FACTS):
        raise ValueError("invalid_world_input")
    streams, issues = defaultdict(list), []
    boots = defaultdict(set)
    for row in facts:
        check_fact(row)
        if row["map_revision"] != map_revision or row["frame"] != frame:
            issues.append(dict(entity_id=row["entity_id"], predicate=row["predicate"],
                               modality=row["modality"], reason="scope"))
            continue
        source = (*key(row), row["modality"], row["source_id"])
        boots[row["source_id"]].add(row.get("boot_id"))
        streams[source].append(row)
    by_fact = defaultdict(list)
    for source, stream in sorted(streams.items()):
        stream.sort(key=lambda r: (r["seq"], encoded(r)))
        bad = any(a.get("boot_id") != b.get("boot_id") or a["capture_ms"] > b["capture_ms"]
                  or (a["seq"] == b["seq"] and encoded(a) != encoded(b))
                  for a,b in zip(stream, stream[1:]))
        row = stream[-1]
        delta = now_ms-row["capture_ms"]
        error = row.get("clock_error_ms", 0)
        reason = ("source_conflict" if bad or len(boots[row["source_id"]]) != 1 else
                  "future" if delta < -error else
                  "expired" if delta + error >= row["ttl_ms"] else
                  "low_confidence" if row["confidence"] < min_confidence else None)
        if reason:
            issues.append(dict(entity_id=source[0], predicate=source[1], modality=source[2], reason=reason))
        else:
            by_fact[key(row)].append(row)
    entities = defaultdict(list)
    newest = max((r["capture_ms"]+r.get("clock_error_ms",0)
                  for rows in by_fact.values() for r in rows), default=0)
    for (entity, predicate), rows in sorted(by_fact.items()):
        values = {(type(r["value"]) is bool, r["value"], r.get("unit")) for r in rows}
        left = min(r["capture_ms"]-r.get("clock_error_ms", 0) for r in rows)
        reason = "conflict" if len(values) != 1 else "skew" if newest-left > max_skew_ms else None
        if reason:
            issues.append(dict(entity_id=entity, predicate=predicate, reason=reason))
            continue
        sources = [{k:v for k,v in r.items() if k not in
                    ("entity_id","predicate","map_revision","frame","value","unit")} for r in rows]
        entities[entity].append(dict(predicate=predicate, value=rows[0]["value"], unit=rows[0].get("unit"),
                                     modalities=sorted({r["modality"] for r in rows}), sources=sources,
                                     confidence=min(r["confidence"] for r in rows),
                                     expires_ms=min(r["capture_ms"]+r["ttl_ms"]-r.get("clock_error_ms",0)
                                                    for r in rows)))
    result = dict(schema=SCHEMA, map_revision=map_revision, frame=frame, observed_at_ms=now_ms,
                  entities=[dict(entity_id=k, facts=v) for k,v in entities.items()],
                  issues=sorted(issues,key=encoded))
    result["snapshot_id"] = sha256(encoded(result)).hexdigest()
    if len(encoded(result)) > MAX_BYTES:
        raise ValueError("world_capacity")
    return result
