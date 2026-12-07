"""Registered, read-only method release protocol over the existing compute provider."""
import hashlib
from importlib.util import find_spec
from pathlib import Path

from edge_contracts.calibration_method import SPEC_FIELDS, description_digest, validate_description
from calibration.methods import SOURCE_DIGESTS, selected


ROUTES = {"detect": "/detect", "measure": "/measure-board", "views": "/plan-views",
          "fit": "/fit", "verify": "/verify", "camera-sample": "/camera-sample",
          "camera-fit": "/camera-fit", "camera-verify": "/camera-verify"}
GEOMETRY_ERRORS = frozenset({"insufficient spread of target poses", "hole correspondence unresolved",
    "independent hole center residual exceeds 25 mm", "ambiguous multi-view four-hole correspondence",
    "unresolved multi-view four-hole correspondence", "insufficient independent board poses",
    "repeated observation or board pose", "insufficient independent plane normals for translation",
    "degenerate lidar plane normals"})


def describe(method, profile):
    actions = ["describe", "detect", "measure", "views", "fit", "verify"]
    if "score_view_geometry" in method.spec["entrypoints"]:
        actions.append("score_view_geometry")
    if (profile.get("estimate_intrinsics") and method.spec["id"] == "four_hole_board"
            and profile["camera"].get("image_geometry") == "pinhole"):
        actions.extend(("camera-sample", "camera-fit", "camera-verify"))
    modules = ({v.split(":")[0] for v in method.spec["entrypoints"].values()}
               | set(method.spec.get("source_modules", []))
               | {"calibration.board_provider", "calibration.method_provider", "calibration.methods",
                  "calibration.view_planner", "edge_contracts.calibration_method"})
    if "camera-fit" in actions:
        modules |= {"calibration.intrinsic_geometry", "calibration.intrinsic_joint_fit",
                    "calibration.intrinsic_information"}
    sources = {}
    for module in sorted(modules):
        found = find_spec(module)
        if found is None or not found.origin:
            raise ValueError("calibration_method_source_unavailable")
        actual = hashlib.sha256(Path(found.origin).read_bytes()).digest()
        if SOURCE_DIGESTS.setdefault(found.origin, actual) != actual:
            raise ValueError("calibration_provider_source_changed_restart_required")
        sources[module] = actual.hex()
    return validate_description(dict(method={k: v for k, v in method.spec.items() if k in SPEC_FIELDS},
                                     method_sha256=method.sha256, source_modules=sources, actions=actions))


def dispatch(request, profile, directory, compute):
    if (not isinstance(request, dict)
            or set(request) - {"schema_version", "action", "method_sha256", "arguments", "expected_description_sha256"}
            or type(request.get("schema_version")) is not int or request["schema_version"] != 1
            or not isinstance(request.get("arguments"), dict)):
        raise ValueError("calibration_method_request_invalid")
    method = selected(profile)
    description = describe(method, profile)
    action = request.get("action")
    if not isinstance(action, str) or action not in description["actions"]:
        raise ValueError("calibration_method_action_unavailable")
    if ((action != "describe" or "method_sha256" in request)
            and request.get("method_sha256") != method.sha256):
        raise ValueError("calibration_algorithm_binding_changed")
    if (action != "describe" and request.get("expected_description_sha256") != description_digest(description)):
        raise ValueError("calibration_provider_release_identity_changed")
    args = request["arguments"]
    if args.get("method_sha256", method.sha256) != method.sha256:
        raise ValueError("calibration_algorithm_binding_changed")
    if action == "describe":
        if args:
            raise ValueError("calibration_method_description_arguments_invalid")
        result = description
    elif action == "score_view_geometry":
        if set(args) != {"planes"} or not isinstance(args["planes"], list) or len(args["planes"]) > 256:
            raise ValueError("calibration_method_score_arguments_invalid")
        result = method.call(action, args["planes"])
    else:
        try:
            result = compute(profile, directory, ROUTES[action], dict(args, method_sha256=method.sha256))
        except ValueError as exc:
            detail = str(exc)
            if action in ("fit", "verify") and (detail in GEOMETRY_ERRORS
                    or ": board residual exceeds limit (" in detail):
                raise ValueError("geometry_rejected:" + detail) from exc
            raise
    # Fail closed if a deployment mutates the source during a read-only computation.
    if selected(profile).sha256 != method.sha256 or describe(method, profile) != description:
        raise ValueError("calibration_method_source_changed_during_call")
    if not isinstance(result, dict):
        raise ValueError("calibration_method_result_invalid")
    return {"schema_version": 1, "method_sha256": method.sha256, "result": result}
