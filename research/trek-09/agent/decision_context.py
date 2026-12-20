"""SDD-112 AC-1. Stateless, task-local projection for the existing feedback planner."""
from __future__ import annotations

import json
import math
import re

from edge_contracts.errors import Refused, failure

VERSION = "1.0.1"
WINDOW = 5
DEFAULT_BYTES = 16384
# Explicit vocabulary. An unknown provider field never becomes model input
# just because there is room. Sites can declare additional receipt predicates.
_REQUIRED = frozenset("""
outcome detected verified paused_for_operator waiting_for_operator operator_zone_clear_required
confidence confidence_score uncertainty uncertainty_m quality evidence_quality evidence_state
source source_id source_ref source_seq evidence_ref frame frame_id stamp_ns capture_ns capture_time
camera_frame camera_stamp_ns
capture_time_ns receive_mono_ns age_ms max_age_ms skew_ms clock_epoch clock_synced time_valid
map_revision calibration_id calibration_epoch valid_until_ns valid fresh stale missing unknown
conflict conflicts conflicting conflict_count revoked quarantined operation_unknown accepted
blocked reason_code error_code status identity visible target_visible occluded localization_valid
min_clearance_m clearance_margin_m motion_allowed operator_required
""".split())
_EXTRA = frozenset("""
kind sample_count samples_count recorded_count accepted_count required_count distinct_poses
new_sample_recorded repeated_pose partial_markers distinct_pose candidate_views view_count
board_not_visible coverage coverage_ratio residual_m error_m elapsed_ms distance_m range_m
remaining missing_count attempts progress progress_pct sample_index calibration_status
""".split())
# Identifiers and short state labels, never arbitrary diagnostic prose, URL or paths.
_LABEL = re.compile(r"[\w-][\w.-]{0,95}\Z")
_PRIVATE = re.compile(r"secret|token|password|passwd|api_key|credential|bearer|private|authorization|"
                      r"endpoint|topic|source_host|robot_id|clock_domain|environment|sha256", re.I)
_PENDING = {"RUNNING", "VERIFYING", "UNKNOWN", "OUTCOME_UNKNOWN", "RECOVERY_REQUIRED", "DISPATCHED"}
_PAUSES = ("paused_for_operator", "waiting_for_operator")
_ARGS = frozenset("target target_id sensor camera frame x_m y_m yaw_rad goal_ref view_ref".split())
_TIMES = {"stamp_ns", "camera_stamp_ns", "perimeter_stamp_ns", "capture_ns",
          "capture_time_ns", "receive_mono_ns", "valid_until_ns"}
_SOURCE = {"stamp_ns", "perimeter_stamp_ns", "camera_frame"}
_BOOL = frozenset("""
detected verified paused_for_operator waiting_for_operator operator_zone_clear_required
clock_synced time_valid valid fresh stale conflict conflicting revoked quarantined
operation_unknown accepted blocked visible target_visible occluded localization_valid
motion_allowed operator_required
""".split())


def safe_scalar(value):
    if type(value) is str:
        return bool(_LABEL.fullmatch(value) and not _PRIVATE.search(value)
                    and not re.fullmatch(r"(?:\d+\.){3}\d+", value))
    return (type(value) is bool or type(value) is int and value.bit_length() <= 64
            or type(value) is float and math.isfinite(value))


def _incomplete(reason, limit):
    return failure(Refused, "反馈规划缺少可完整表达的证据，请检查观测与上下文预算",
                   "planner.context_incomplete", "planner", {"reason": reason, "limit_bytes": limit})


def _required(goals, policy):
    names = {g["field"] for g in goals.values()}
    for g in goals.values():
        names.update(g[k] for k in ("operator_pause_field", "observation_epoch_field") if g.get(k))
    for rule in policy.get("receipt_conditions", {}).values():
        names.update(rule[k] for k in ("field", "skip_when_true") if rule.get(k))
    return _REQUIRED | {k for k in names if _LABEL.fullmatch(k) and not _PRIVATE.search(k)}


def _scalar_fact(key, value):
    if not safe_scalar(value):
        return None
    if key in _TIMES:
        if type(value) is str and re.fullmatch(r"[1-9][0-9]{0,19}", value):
            value = int(value)
        if type(value) is not int or not 0 < value < 2**64:
            return None
        # Keep nanosecond precision through JSON decoders using binary64.
        return value if value < 2**53 else str(value)
    if key == "capture_time":
        return value if type(value) in (int, float) and value > 0 else None
    if key in ("confidence", "confidence_score"):
        return value if type(value) in (int, float) and 0 <= value <= 1 else None
    if key in ("source", "source_ref", "source_id", "camera_frame", "frame", "frame_id"):
        return value if type(value) is str else None
    if key in _BOOL:
        return value if type(value) is bool else None
    return value


def _facts(data, required):
    # Do not flatten arbitrary nested payloads or override a conflicting observation.
    facts, invalid = {}, []
    for key in sorted(required.intersection(data)):
        value = data[key]
        if key == "source" and type(value) is dict:
            source, bad = _facts(value, _SOURCE)
            invalid.extend("source." + name for name in bad)
            facts[key] = source or None
        else:
            facts[key] = _scalar_fact(key, value)
        if facts[key] is None:
            invalid.append(key)
    return facts, invalid


def _continuity(history, start, required):
    """Keep unresolved work across epochs, never reuse old geometry as current."""
    pending, paused, older, last_failure = [], {}, {}, None
    for i, step in enumerate(history, 1):
        ev = step.get("evidence") or {}
        status = step.get("status")
        if status in _PENDING or ev.get("operation_unknown") is True:
            pending.append({"step": i, "tool": step["tool"], "state": status})
        if status in ("BLOCKED", "FAILED", "RECOVERY_REQUIRED"):
            last_failure = {"step": i, "tool": step["tool"], "state": status}
        for key in _PAUSES:
            if ev.get(key) is True:
                paused[key] = i
            elif ev.get(key) is False and status == "SUCCEEDED":
                paused.pop(key, None)
        if i <= start:
            continue
        facts, _ = _facts(ev, required)
        nested = ev.get("observation")
        if type(nested) is dict:
            sub, _ = _facts(nested, required)
            for key, value in sub.items():
                if key in facts and (type(value) != type(facts[key]) or facts[key] != value):
                    facts[key] = "conflicting"
                else:
                    facts[key] = value
        for key, value in facts.items():
            if i <= len(history)-WINDOW:
                older[key] = {"step": i, "value": value}
            else:
                older.pop(key, None)
    return dict(unresolved_operations=pending, pending_pauses=paused, last_failure=last_failure,
                historical_only=older)


def project(context, history, epoch_start, goals, policy, summarize):
    """Return additive v1 metadata; the journal and authorization inputs are untouched."""
    limit = policy.get("decision_context_max_bytes", DEFAULT_BYTES)
    if type(limit) is not int or not 256 <= limit <= 65536:
        raise _incomplete("invalid_budget", DEFAULT_BYTES)
    required = _required(goals, policy)
    meta = dict(version=VERSION, limit_bytes=limit, epoch_start=epoch_start+1,
                **_continuity(history, epoch_start, required))
    rows, optional, omissions = [], [], {}
    def omit(kind, count=1):
        if count:
            omissions[kind] = omissions.get(kind, 0) + count

    start = max(epoch_start, len(history)-WINDOW)
    omit("earlier_steps", start)
    for index in range(start, len(history)):
        step = history[index]
        row = summarize(step)
        ev = step.get("evidence") or {}
        facts, bad = _facts(ev, required)
        row.update(step=index+1, facts=facts)
        nested = ev.get("observation")
        nested = nested if type(nested) is dict else {}
        sub, bad_sub = _facts(nested, required)
        if sub:
            row["observation_facts"] = sub
        conflicts = {k for k in sub.keys() & facts.keys()
                     if type(sub[k]) != type(facts[k]) or sub[k] != facts[k]}
        sources = [g["source"] for g in (facts, sub) if type(g.get("source")) is dict]
        for original in (ev, nested):
            if type(original.get("source")) is dict:
                omit("source_fields", len(original["source"].keys() - _SOURCE))
        for field, key in (("camera_stamp_ns", "stamp_ns"), ("camera_frame", "camera_frame")):
            values = [s[key] for s in sources if key in s]
            values.extend(g[field] for g in (facts, sub) if field in g)
            if len(set(values)) > 1:
                conflicts.add(field)
        if conflicts:
            row["conflicting_fields"] = sorted(conflicts)
        if bad or bad_sub:
            row["unknown_fields"] = sorted(set(bad+bad_sub))
        available = {k for group in (facts, sub, *sources) for k,v in group.items()
                     if v is not None and type(v) is not dict}
        row["missing"] = [name for name, group in (
            ("source", {"source", "source_id", "source_ref", "camera_frame"}),
            ("time", {"capture_time", "stamp_ns", "capture_ns", "capture_time_ns", "camera_stamp_ns"}),
            ("confidence", {"confidence", "confidence_score"})) if not group & available]
        args = step.get("args") or {}
        allowed = set(_ARGS)
        for section in ("argument_values", "argument_catalogs", "argument_receipts"):
            allowed.update(policy.get(section, {}).get(step["tool"], {}))
        row["args"] = {k:v for k,v in sorted(args.items())
                       if k in allowed and _LABEL.fullmatch(k) and not _PRIVATE.search(k) and safe_scalar(v)}
        omit("arguments", len(args)-len(row["args"]))
        for key in sorted(_EXTRA.intersection(ev)-facts.keys()):
            if safe_scalar(ev[key]) and len(facts) < 18:
                facts[key] = ev[key]
                optional.append((facts, key))
        # Omission counts concern fields, never their private names or raw values.
        included = set(facts)
        nested_included = set(sub)
        if "scene" in row:
            (included if ev.get("scene_slice") else nested_included).add("scene_slice")
        if "options" in row:
            included.add("view_options")
        if "navigation" in row:
            included.add("navigation_context")
        if nested_included:
            included.add("observation")
            omit("observation_fields", len(nested.keys() - nested_included))
        omit("evidence_fields", len(ev.keys() - included))
        if "options" in row and isinstance(ev.get("view_options"), list):
            omit("view_options", len(ev["view_options"])-len(row["options"]))
        rows.append(row)
    packet = {**context, "decision_context": meta, "observations": rows}
    while True:
        meta.update(omitted_count=sum(omissions.values()), omitted_kinds=dict(sorted(omissions.items())),
                    more_ref="task.steps" if omissions else None)
        try:
            encoded = json.dumps(packet, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
        except (ValueError, TypeError, UnicodeError):
            raise _incomplete("invalid_input", limit) from None
        if len(encoded) <= limit:
            return json.loads(encoded)
        if not optional:
            raise _incomplete("required_facts", limit)
        # Oldest observation loses optional metrics first.
        facts, key = optional.pop(0)
        del facts[key]
        omit("budget")
