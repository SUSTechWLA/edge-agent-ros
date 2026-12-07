"""Pure-data contract for independently deployed calibration method services (SDD-076)."""
import copy
import hashlib
import math
import re

from .trace_content import encoded


SHA256 = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
ACTIONS = frozenset({"describe", "detect", "measure", "views", "fit", "verify",
                     "score_view_geometry", "camera-sample", "camera-fit", "camera-verify"})
REQUIRED_ACTIONS = frozenset({"describe", "detect", "measure", "views", "fit", "verify"})
SPEC_FIELDS = frozenset({"id", "label", "target", "plane_feature", "geometry_type", "geometry_key",
                         "metric_fields", "min_fit", "min_holdout", "clip", "clock_supported"})


def description_digest(description):
    return hashlib.sha256(encoded(validate_description(description))).hexdigest()


def unpack_response(response, expected_sha=None):
    if (not isinstance(response, dict) or set(response) != {"schema_version", "method_sha256", "result"}
            or type(response["schema_version"]) is not int or response["schema_version"] != 1
            or not isinstance(response["method_sha256"], str) or not SHA256.fullmatch(response["method_sha256"])
            or not isinstance(response["result"], dict)
            or expected_sha is not None and response["method_sha256"] != expected_sha):
        raise ValueError("calibration_method_response_identity_invalid")
    return response["result"]


def validate_description(value):
    if (not isinstance(value, dict) or set(value) != {"method", "method_sha256", "source_modules", "actions"}
            or not isinstance(value["method_sha256"], str) or not SHA256.fullmatch(value["method_sha256"])):
        raise ValueError("calibration_method_description_invalid")
    spec, actions, sources = value["method"], value["actions"], value["source_modules"]
    if (not isinstance(spec, dict) or set(spec) - SPEC_FIELDS
            or not {"id", "label", "target", "plane_feature", "min_fit", "min_holdout"} <= set(spec)
            or not all(isinstance(spec[k], str) and NAME.fullmatch(spec[k]) for k in ("id", "target", "plane_feature"))
            or not isinstance(spec["label"], str) or not 1 <= len(spec["label"]) <= 160
            or not all(type(spec[k]) is int and 1 <= spec[k] <= 32 for k in ("min_fit", "min_holdout"))
            or "clock_supported" in spec and type(spec["clock_supported"]) is not bool):
        raise ValueError("calibration_method_policy_invalid")
    for key in ("geometry_type", "geometry_key"):
        if key in spec and (not isinstance(spec[key], str) or not NAME.fullmatch(spec[key])):
            raise ValueError("calibration_method_geometry_invalid")
    metrics = spec.get("metric_fields", {})
    if (not isinstance(metrics, dict) or len(metrics) > 16
            or not all(isinstance(k, str) and NAME.fullmatch(k) and type(v) is int and 1 <= v <= 8
                       for k, v in metrics.items())):
        raise ValueError("calibration_method_metrics_invalid")
    clip = spec.get("clip", {})
    if (not isinstance(clip, dict)
            or set(clip) - {"frames", "max_frames", "duration_s", "max_gap_s", "max_drift_m", "max_rotation_deg"}
            or not all(type(v) in (int, float) and math.isfinite(v) and 0 < v <= 3600 for v in clip.values())
            or any(type(clip[k]) is not int or not 1 <= clip[k] <= 256 for k in ("frames", "max_frames") if k in clip)):
        raise ValueError("calibration_method_clip_invalid")
    if (not isinstance(actions, list) or not all(isinstance(a, str) for a in actions)
            or len(actions) != len(set(actions)) or not REQUIRED_ACTIONS <= set(actions) <= ACTIONS):
        raise ValueError("calibration_method_actions_invalid")
    if (not isinstance(sources, dict) or not 1 <= len(sources) <= 32
            or not all(isinstance(k, str) and NAME.fullmatch(k) and isinstance(v, str) and SHA256.fullmatch(v)
                       for k, v in sources.items())):
        raise ValueError("calibration_method_source_identity_invalid")
    return copy.deepcopy(value)
