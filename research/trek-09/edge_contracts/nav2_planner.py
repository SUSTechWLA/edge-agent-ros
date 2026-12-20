"""Pure-stdlib contracts for Phase 1 Nav2 + ROAM read-only planner fusion (SDD-097).

Enforces strict Layer-0 stdlib-only package boundaries:
- Canonical map & costmap SHA-256 binding (rejects silent revision/frame echo);
- Deterministic ROAM hard/soft constraint projection into Nav2 Costmap2D (0..255);
- Explicit vehicle kinematic profile validation (LingAo differential & Ackermann UGV);
- Independent SE(2) candidate path, swept-footprint clearance, and curvature/reverse verifier;
- Structured backend receipts, capability compatibility checks, and controlled fallback rules.
"""
from __future__ import annotations

import collections
import hashlib
import json
import math
import re
from typing import Any

from edge_contracts.occupancy import Grid, clearance_mask, finite, grid_cells_bytes
from edge_contracts.semantic_costmap import (
    LOCOMOTION_PROFILES,
    conditional_preference_cost,
    monotonic_cell_admitted,
    semantic_hold_required,
    validate_semantic_layers,
)

CONTRACT_VERSION = "1.0.1"
ROAM_BACKEND_ID = "roam.grid_corridor"
ROAM_BACKEND_VERSION = "1.8.1"
NAV2_BACKEND_ID = "nav2.compute_path_to_pose"
NAV2_DEFAULT_TIMEOUT_S = 5.0
NAV2_MAX_TIMEOUT_S = 30.0

NAV2_COST_FREE = 0
NAV2_COST_MAX_SOFT = 220
NAV2_COST_INSCRIBED = 253
NAV2_COST_LETHAL = 254
NAV2_COST_UNKNOWN = 255

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
_REV_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")

# Explicit Nav2 planner capability matrix: holonomic 2D grid planners MUST NOT be
# accepted for non-holonomic Ackermann profiles requiring minimum turning radius / goal yaw.
NAV2_PLANNER_CAPABILITIES: dict[str, dict[str, Any]] = {
    "NavfnPlanner": {
        "planner_id": "NavfnPlanner",
        "supports_non_holonomic": False,
        "supports_goal_yaw": False,
        "supports_reverse": False,
        "description": "Nav2 2D NavFn Dijkstra/A* holonomic grid planner",
    },
    "SmacPlanner2D": {
        "planner_id": "SmacPlanner2D",
        "supports_non_holonomic": False,
        "supports_goal_yaw": False,
        "supports_reverse": False,
        "description": "Nav2 2D Smac holonomic grid planner",
    },
    "SmacPlannerHybrid": {
        "planner_id": "SmacPlannerHybrid",
        "supports_non_holonomic": True,
        "supports_goal_yaw": True,
        "supports_reverse": True,
        "description": "Nav2 Hybrid-A* SE(2) Dubins/Reeds-Shepp planner for Ackermann vehicles",
    },
    "SmacPlannerLattice": {
        "planner_id": "SmacPlannerLattice",
        "supports_non_holonomic": True,
        "supports_goal_yaw": True,
        "supports_reverse": True,
        "description": "Nav2 State Lattice SE(2) non-holonomic planner",
    },
}

BUILTIN_VEHICLE_PROFILES: dict[str, dict[str, Any]] = {
    "lingao_wheeled": {
        "profile_id": "lingao_wheeled",
        "embodiment_id": "lingao.orin_nx.wheeled",
        "kinematics": "differential_drive",
        "footprint_radius_m": 0.30,
        "length_m": 0.702,
        "width_m": 0.495,
        "wheelbase_m": 0.300,
        "min_turning_radius_m": 0.0,
        "can_rotate_in_place": True,
        "allow_reverse": True,
        "require_goal_yaw": False,
        "goal_yaw_tolerance_rad": math.pi,
        "clearance_margin_m": 0.08,
        "min_steppable": 0.70,
        "max_linear_mps": 0.85,
        "default_nav2_planner_id": "NavfnPlanner",
    },
    "ackermann_wheeled": {
        "profile_id": "ackermann_wheeled",
        "embodiment_id": "ackermann.ugv.wheeled",
        "kinematics": "ackermann_steering",
        "footprint_radius_m": 0.34,
        "length_m": 0.920,
        "width_m": 0.620,
        "wheelbase_m": 0.560,
        "min_turning_radius_m": 1.15,
        "max_steering_angle_rad": 0.453,
        "can_rotate_in_place": False,
        "allow_reverse": False,
        "require_goal_yaw": True,
        "goal_yaw_tolerance_rad": 0.26,
        "clearance_margin_m": 0.10,
        "min_steppable": 0.75,
        "max_linear_mps": 1.00,
        "default_nav2_planner_id": "SmacPlannerHybrid",
    },
    "quadruped_legged": {
        "profile_id": "quadruped_legged",
        "embodiment_id": "unitree.go1.quadruped",
        "kinematics": "quadruped_legged",
        "footprint_radius_m": 0.28,
        "length_m": 0.645,
        "width_m": 0.280,
        "wheelbase_m": 0.376,
        "min_turning_radius_m": 0.0,
        "can_rotate_in_place": True,
        "allow_reverse": True,
        "require_goal_yaw": False,
        "goal_yaw_tolerance_rad": math.pi,
        "clearance_margin_m": 0.06,
        "min_steppable": 0.35,
        "max_linear_mps": 1.20,
        "default_nav2_planner_id": "NavfnPlanner",
    },
}


def wrap_angle(angle: float) -> float:
    """Wrap angle in radians into (-pi, pi]."""
    return math.atan2(math.sin(angle), math.cos(angle))


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _sha256_prefixed(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _valid_pose_xy_or_se2(pose: Any) -> tuple[float, float, float | None]:
    if not isinstance(pose, (list, tuple)) or len(pose) not in (2, 3):
        raise ValueError("planner.invalid_pose")
    if not all(finite(v) for v in pose):
        raise ValueError("planner.invalid_pose")
    yaw = wrap_angle(float(pose[2])) if len(pose) == 3 else None
    return float(pose[0]), float(pose[1]), yaw


def validate_vehicle_profile(profile: str | dict[str, Any] | None, *, fallback_radius_m: float = 0.30) -> dict[str, Any]:
    """Validate and normalize a vehicle profile dict or built-in profile ID."""
    if profile is None:
        base = dict(BUILTIN_VEHICLE_PROFILES["lingao_wheeled"])
        base["footprint_radius_m"] = float(fallback_radius_m)
        return base
    if isinstance(profile, str):
        key = profile.strip()
        if key not in BUILTIN_VEHICLE_PROFILES:
            raise ValueError(f"planner.profile_invalid:unknown:{key}")
        return dict(BUILTIN_VEHICLE_PROFILES[key])
    if not isinstance(profile, dict):
        raise ValueError("planner.profile_invalid:not_object")
    pid = str(profile.get("profile_id") or profile.get("id") or "custom_wheeled").strip()
    if not _ID_RE.fullmatch(pid):
        raise ValueError("planner.profile_invalid:bad_id")
    base = dict(BUILTIN_VEHICLE_PROFILES.get(pid, BUILTIN_VEHICLE_PROFILES["lingao_wheeled"]))
    base.update(profile)
    base["profile_id"] = pid
    kin = str(base.get("kinematics") or "").strip()
    if kin not in ("differential_drive", "ackermann_steering", "quadruped_legged", "omnidirectional"):
        raise ValueError(f"planner.profile_invalid:kinematics:{kin}")
    rad = base.get("footprint_radius_m")
    if not finite(rad) or not 0.05 <= float(rad) <= 3.0:
        raise ValueError("planner.profile_invalid:footprint_radius")
    min_r = base.get("min_turning_radius_m", 0.0)
    if not finite(min_r) or float(min_r) < 0.0 or float(min_r) > 50.0:
        raise ValueError("planner.profile_invalid:min_turning_radius")
    can_rot = base.get("can_rotate_in_place", kin != "ackermann_steering")
    allow_rev = base.get("allow_reverse", kin != "ackermann_steering")
    req_yaw = base.get("require_goal_yaw", kin == "ackermann_steering")
    yaw_tol = base.get("goal_yaw_tolerance_rad", 0.26 if req_yaw else math.pi)
    if not isinstance(can_rot, bool) or not isinstance(allow_rev, bool) or not isinstance(req_yaw, bool):
        raise ValueError("planner.profile_invalid:boolean_flag")
    if not finite(yaw_tol) or not 0.01 <= float(yaw_tol) <= math.pi + 1e-6:
        raise ValueError("planner.profile_invalid:goal_yaw_tolerance")
    if kin == "ackermann_steering":
        if can_rot:
            raise ValueError("planner.profile_invalid:ackermann_cannot_rotate_in_place")
        if float(min_r) <= 0.05:
            raise ValueError("planner.profile_invalid:ackermann_requires_min_turning_radius")
    min_step = base.get("min_steppable", LOCOMOTION_PROFILES.get(pid, {}).get("min_steppable", 0.70))
    if not finite(min_step) or not 0.0 <= float(min_step) <= 1.0:
        raise ValueError("planner.profile_invalid:min_steppable")
    base["footprint_radius_m"] = float(rad)
    base["min_turning_radius_m"] = float(min_r)
    base["can_rotate_in_place"] = can_rot
    base["allow_reverse"] = allow_rev
    base["require_goal_yaw"] = req_yaw
    base["goal_yaw_tolerance_rad"] = float(yaw_tol)
    base["min_steppable"] = float(min_step)
    base["wheelbase_m"] = float(base.get("wheelbase_m", 0.56 if kin == "ackermann_steering" else 0.30))
    base["length_m"] = float(base.get("length_m", 2.0 * float(rad)))
    base["width_m"] = float(base.get("width_m", 1.6 * float(rad)))
    base["clearance_margin_m"] = float(base.get("clearance_margin_m", 0.08))
    if "default_nav2_planner_id" not in base:
        base["default_nav2_planner_id"] = "SmacPlannerHybrid" if kin == "ackermann_steering" else "NavfnPlanner"
    base["profile_digest"] = _sha256_prefixed(
        _canonical_json({k: v for k, v in base.items() if k != "profile_digest"})
    )
    return base


def canonical_map_digest(
    grid_dict: dict[str, Any],
    *,
    avoid: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    semantic_layers: dict[str, Any] | None = None,
    map_id: str = "",
    map_revision: str = "",
) -> str:
    """Compute a deterministic content SHA-256 binding map geometry, cells, avoid zones, and semantic priors."""
    g = Grid(grid_dict)
    h = hashlib.sha256()
    header = {
        "map_id": str(map_id or ""),
        "map_revision": str(map_revision or ""),
        "frame": g.frame,
        "width": g.width,
        "height": g.height,
        "resolution": round(float(g.resolution), 6),
        "origin": [round(float(g.ox), 6), round(float(g.oy), 6), round(float(g.yaw), 6)],
        "avoid": [
            {
                "center": [round(float(r["center"][0]), 4), round(float(r["center"][1]), 4)],
                "radius": round(float(r["radius"]), 4),
            }
            for r in (avoid or ())
            if isinstance(r, dict) and isinstance(r.get("center"), (list, tuple)) and len(r["center"]) >= 2
        ],
    }
    h.update(_canonical_json(header))
    h.update(b"\x00CELLS\x00")
    h.update(grid_cells_bytes(grid_dict))
    if isinstance(semantic_layers, dict):
        sem_meta = {
            "source_ref": str(semantic_layers.get("source_ref") or ""),
            "locomotion_profile": str(semantic_layers.get("locomotion_profile") or ""),
            "risk_block": round(float(semantic_layers.get("risk_block", 0.80)), 4),
            "min_traversable": round(float(semantic_layers.get("min_traversable", 0.35)), 4),
            "min_steppable": round(float(semantic_layers.get("min_steppable", 0.0)), 4),
        }
        h.update(b"\x00SEM\x00")
        h.update(_canonical_json(sem_meta))
        for ch in ("risk", "traversable", "preferred", "steppable"):
            arr = semantic_layers.get(ch)
            if isinstance(arr, (list, tuple)):
                h.update(ch.encode("ascii"))
                h.update(bytes(max(0, min(255, int(round(float(v) * 255.0)))) for v in arr))
    return "sha256:" + h.hexdigest()


def check_planner_capability(planner_id: str, vehicle_profile: dict[str, Any]) -> tuple[bool, str | None]:
    """Check whether the requested Nav2 planner_id can honor the vehicle's kinematic constraints."""
    cap = NAV2_PLANNER_CAPABILITIES.get(planner_id)
    if cap is None:
        return False, f"planner.unknown_planner_id:{planner_id}"
    needs_non_holonomic = (
        not vehicle_profile.get("can_rotate_in_place", True)
        or float(vehicle_profile.get("min_turning_radius_m", 0.0)) > 0.05
    )
    if needs_non_holonomic and not cap["supports_non_holonomic"]:
        return False, "planner.kinematics_unsupported"
    if vehicle_profile.get("require_goal_yaw", False) and not cap["supports_goal_yaw"]:
        return False, "planner.goal_yaw_unsupported"
    return True, None


def validate_planner_request_context(request: dict[str, Any], *, now_ns: int | None = None) -> dict[str, Any]:
    """Validate map binding, localization freshness/transform, vehicle profile, and backend options.

    Returns a normalized context dict on success, or raises ValueError with a stable error code.
    Invalid map, localization, frame, or profile constraints MUST fail before calling any backend
    so neither ROAM nor Nav2 can silently bypass safety checks via fallback.
    """
    pub = Grid(request["published_grid"])
    live = Grid(request["live_grid"])
    allow_window = bool(request.get("allow_live_window", False))
    if pub.frame != live.frame:
        raise ValueError("planner.frame_mismatch")
    if not allow_window and (
        pub.width != live.width
        or pub.height != live.height
        or not math.isclose(pub.resolution, live.resolution, rel_tol=1e-9, abs_tol=1e-9)
        or not math.isclose(pub.ox, live.ox, rel_tol=1e-9, abs_tol=1e-6)
        or not math.isclose(pub.oy, live.oy, rel_tol=1e-9, abs_tol=1e-6)
        or not math.isclose(pub.yaw, live.yaw, rel_tol=1e-9, abs_tol=1e-6)
    ):
        raise ValueError("exploration.map_geometry_changed")

    backend = str(request.get("planner_backend") or "roam").strip().lower()
    if backend not in ("roam", "nav2"):
        raise ValueError(f"planner.backend_unsupported:{backend}")

    profile = validate_vehicle_profile(
        request.get("vehicle_profile"),
        fallback_radius_m=float(request.get("footprint_radius", 0.30)),
    )

    # Validate start_pose / goal_pose (preserving explicit SE(2) yaw when supplied)
    raw_start = request.get("start_pose", request.get("pose"))
    raw_goal = request.get("goal_pose", request.get("goal"))
    sx, sy, syaw = _valid_pose_xy_or_se2(raw_start)
    gx, gy, gyaw = _valid_pose_xy_or_se2(raw_goal)
    if profile["require_goal_yaw"] and gyaw is None:
        raise ValueError("planner.goal_yaw_required")
    if not profile["can_rotate_in_place"] and syaw is None:
        raise ValueError("planner.start_yaw_required")
    default_heading = math.atan2(gy - sy, gx - sx) if math.hypot(gx - sx, gy - sy) > 1e-6 else 0.0
    start_pose = [sx, sy, default_heading if syaw is None else syaw]
    goal_pose = [gx, gy, default_heading if gyaw is None else gyaw]

    # Map reference & revision/digest binding
    map_ref_in = request.get("map_ref")
    map_id = ""
    map_revision = ""
    if map_ref_in is not None:
        if not isinstance(map_ref_in, dict):
            raise ValueError("planner.map_ref_invalid")
        map_id = str(map_ref_in.get("id") or map_ref_in.get("map_id") or "").strip()
        map_revision = str(map_ref_in.get("revision") or "").strip()
        ref_frame = str(map_ref_in.get("frame") or pub.frame).strip()
        if not map_id or not _ID_RE.fullmatch(map_id):
            raise ValueError("planner.map_ref_invalid")
        if not map_revision or not _REV_RE.fullmatch(map_revision):
            raise ValueError("planner.map_ref_invalid")
        if ref_frame != pub.frame:
            raise ValueError("planner.frame_mismatch")
        expected_rev = request.get("expected_map_revision")
        if expected_rev is not None and str(expected_rev).strip() != map_revision:
            raise ValueError("planner.map_revision_mismatch")
    elif backend == "nav2" and request.get("require_map_ref", True):
        raise ValueError("planner.map_ref_required")

    map_digest = canonical_map_digest(
        request["published_grid"],
        avoid=request.get("avoid") or (),
        semantic_layers=request.get("semantic_layers"),
        map_id=map_id,
        map_revision=map_revision,
    )
    if isinstance(map_ref_in, dict) and map_ref_in.get("content_digest"):
        if str(map_ref_in["content_digest"]) != map_digest:
            raise ValueError("planner.map_digest_mismatch")

    # Localization freshness, epoch & verified transform source
    loc_in = request.get("localization")
    loc_norm: dict[str, Any] | None = None
    if loc_in is not None:
        if not isinstance(loc_in, dict):
            raise ValueError("planner.localization_invalid")
        if loc_in.get("fresh") is False:
            raise ValueError("planner.localization_stale")
        loc_frame = str(loc_in.get("frame") or "").strip()
        if loc_frame and loc_frame != pub.frame:
            raise ValueError("planner.frame_mismatch")
        tf_src = str(loc_in.get("transform_source") or "").strip()
        tf_valid = loc_in.get("transform_valid", True)
        if tf_valid is False or not tf_src:
            raise ValueError("planner.transform_invalid")
        epoch = loc_in.get("epoch")
        if epoch is None or str(epoch).strip() == "":
            raise ValueError("planner.localization_epoch_missing")
        stamp_ns = loc_in.get("stamp_ns")
        if stamp_ns is not None:
            if type(stamp_ns) is not int or stamp_ns <= 0:
                raise ValueError("planner.localization_invalid")
            ref_now = now_ns if now_ns is not None else request.get("stamp_ns")
            max_age_s = float(loc_in.get("max_age_s", 2.0))
            if type(ref_now) is int and ref_now > 0 and (ref_now - stamp_ns) > int(max_age_s * 1_000_000_000):
                raise ValueError("planner.localization_stale")
        loc_norm = {
            "epoch": str(epoch),
            "frame": loc_frame or pub.frame,
            "transform_source": tf_src,
            "transform_valid": True,
            "fresh": True,
            "stamp_ns": stamp_ns,
        }
    elif backend == "nav2" and request.get("require_localization", True):
        raise ValueError("planner.localization_missing")

    planner_id = str(request.get("planner_id") or profile["default_nav2_planner_id"]).strip()
    timeout_s = float(request.get("timeout_s", NAV2_DEFAULT_TIMEOUT_S))
    if not finite(timeout_s) or not 0.05 <= timeout_s <= NAV2_MAX_TIMEOUT_S:
        raise ValueError("planner.timeout_invalid")

    return {
        "backend": backend,
        "planner_id": planner_id,
        "vehicle_profile": profile,
        "start_pose": start_pose,
        "goal_pose": goal_pose,
        "map_ref": {
            "id": map_id or "anonymous",
            "revision": map_revision or map_digest.removeprefix("sha256:"),
            "frame": pub.frame,
            "map_digest": map_digest,
        },
        "localization": loc_norm,
        "timeout_s": timeout_s,
        "allow_roam_fallback": bool(request.get("allow_roam_fallback", False)),
        "motion_started": bool(request.get("motion_started", False)),
        "correlation_id": str(request.get("correlation_id") or ""),
    }


def build_nav2_costmap_2d(
    published_grid: dict[str, Any],
    live_grid: dict[str, Any],
    bounds: list[float],
    footprint_radius: float,
    avoid: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    *,
    semantic: dict[str, Any] | None = None,
    vehicle_profile: dict[str, Any] | None = None,
    allow_live_window: bool = False,
    outside_live_free: bool = False,
    map_id: str = "",
    map_revision: str = "",
) -> dict[str, Any]:
    """Project ROAM occupancy, bounds, avoid keepouts, and semantic channels into a Nav2 0..255 costmap.

    Hard constraints (occupied cells, outside bounds, keepout avoid zones, semantic risk>=risk_block,
    traversable<min_traversable, steppable<min_steppable) are ALWAYS mapped to 254 (LETHAL_OBSTACLE).
    Soft preferences / non-blocking risk are mapped strictly into [1, 220] (< 253) and can NEVER
    override a hard constraint.
    """
    pub = Grid(published_grid)
    live = Grid(live_grid)
    same_geom = (
        pub.frame == live.frame
        and pub.width == live.width
        and pub.height == live.height
        and math.isclose(pub.resolution, live.resolution, rel_tol=1e-9, abs_tol=1e-9)
        and math.isclose(pub.ox, live.ox, rel_tol=1e-9, abs_tol=1e-6)
        and math.isclose(pub.oy, live.oy, rel_tol=1e-9, abs_tol=1e-6)
        and math.isclose(pub.yaw, live.yaw, rel_tol=1e-9, abs_tol=1e-6)
    )
    if not same_geom and (not allow_live_window or pub.frame != live.frame):
        raise ValueError("exploration.map_geometry_changed")

    prof = validate_vehicle_profile(vehicle_profile, fallback_radius_m=footprint_radius)
    eff_radius = max(float(footprint_radius), float(prof["footprint_radius_m"]))
    # For non-holonomic planners (e.g. SmacPlannerHybrid), motion-primitive chords between
    # collision-checked states can bow by up to ~0.5*res around sharp corners; inflating the
    # Nav2 costmap radius monotonically by +0.5*res prevents corner-chord grazing without
    # relaxing Survey's independent continuous verifier (which checks the exact eff_radius).
    costmap_radius = eff_radius + (0.5 * pub.resolution if not prof["can_rotate_in_place"] else 0.0)
    min_step_override = float(prof.get("min_steppable", 0.0))

    n = pub.width * pub.height
    x0, y0, x1, y1 = (float(v) for v in bounds)
    sem_active = semantic is not None and not semantic.get("stale", False)
    hold = semantic_hold_required(semantic)
    min_step_req = (
        max(float(semantic.get("min_steppable", 0.0)), min_step_override)
        if sem_active
        else 0.0
    )

    pub_clear, _ = clearance_mask(pub, costmap_radius)
    if same_geom:
        live_cells_src = live.cells
    else:
        live_cells_src = [0] * n
        for idx in range(n):
            j = live.index(pub.center(idx))
            live_cells_src[idx] = live.cells[j] if j >= 0 else (0 if outside_live_free else -1)

    # First pass: hard binary obstacles (uninflated raw occupied + hard semantic + keepout)
    # and soft preference cost [0..220]
    data = bytearray(n)
    hard_lethal = 0
    soft_count = 0
    robot_pref = 0.5
    if sem_active and semantic is not None:
        # Use median/mean preferred floor as neutral reference
        pref_arr = semantic["preferred"]
        if pref_arr:
            robot_pref = float(pref_arr[0])

    # Pre-check inflated live clearance for hard obstacle fusion
    live_clear_grid = Grid(
        dict(
            frame=pub.frame,
            width=pub.width,
            height=pub.height,
            resolution=pub.resolution,
            origin=[pub.ox, pub.oy, pub.yaw],
            cells=list(live_cells_src),
        )
    )
    if outside_live_free:
        # Unknown live cells (-1) do not block global reference; occupied live cells (>0) DO block.
        pos_cells = [100 if c > 0 else 0 for c in live_cells_src]
        live_clear_pos, _ = clearance_mask(
            Grid(
                dict(
                    frame=pub.frame,
                    width=pub.width,
                    height=pub.height,
                    resolution=pub.resolution,
                    origin=[pub.ox, pub.oy, pub.yaw],
                    cells=pos_cells,
                )
            ),
            costmap_radius,
        )
    else:
        live_clear_pos, _ = clearance_mask(live_clear_grid, costmap_radius)

    avoid_circles = [
        (float(r["center"][0]), float(r["center"][1]), float(r["radius"]) + costmap_radius)
        for r in (avoid or ())
    ]

    for idx in range(n):
        wx, wy = pub.center(idx)
        in_bounds = (x0 + costmap_radius <= wx <= x1 - costmap_radius) and (y0 + costmap_radius <= wy <= y1 - costmap_radius)
        geom_ok = bool(not hold and pub_clear[idx] and live_clear_pos[idx] and in_bounds)
        if geom_ok and avoid_circles:
            for ax, ay, ar in avoid_circles:
                if math.hypot(wx - ax, wy - ay) <= ar:
                    geom_ok = False
                    break

        if geom_ok and sem_active and semantic is not None:
            geom_ok = monotonic_cell_admitted(
                True,
                risk=semantic["risk"][idx],
                traversable=semantic["traversable"][idx],
                steppable=semantic["steppable"][idx] if "steppable" in semantic else 1.0,
                stale=False,
                risk_block=semantic["risk_block"],
                min_traversable=semantic["min_traversable"],
                min_steppable=min_step_req,
            )

        if not geom_ok:
            data[idx] = NAV2_COST_LETHAL
            hard_lethal += 1
            continue

        # Soft preferences strictly bounded to [0, NAV2_COST_MAX_SOFT] (< 253)
        soft_val = NAV2_COST_FREE
        if sem_active and semantic is not None:
            mult = conditional_preference_cost(
                risk=semantic["risk"][idx],
                preferred=semantic["preferred"][idx],
                robot_preferred=robot_pref,
                steppable=semantic["steppable"][idx] if "steppable" in semantic else 1.0,
                risk_weight=semantic["risk_weight"],
                pref_weight=semantic["pref_weight"],
                steppable_weight=semantic.get("steppable_weight", 0.0),
            )
            # Map multiplier >= 1.0 monotonically into [0, 220]
            if mult > 1.001:
                soft_val = min(NAV2_COST_MAX_SOFT, max(1, int(round((mult - 1.0) * 35.0))))
                soft_count += 1
        data[idx] = soft_val

    # Smooth clearance potential field around ALL lethal cells (walls, obstacles, keepout, stairs)
    # Strictly capped at <= NAV2_COST_MAX_SOFT (220 < 253), so it NEVER overrides hard vetoes or
    # blocks passable narrow doors, while preventing sub-cell corner grazing in Navfn/Smac planners.
    margin_m = float((vehicle_profile or {}).get("clearance_margin_m", 0.08))
    halo_m = max(margin_m + 2.5 * pub.resolution, 0.55)
    max_halo_cells = max(2, int(math.ceil(halo_m / pub.resolution)))
    dist_cells = [-1] * n
    queue: collections.deque[int] = collections.deque()
    w, h = pub.width, pub.height
    for idx in range(n):
        if data[idx] == NAV2_COST_LETHAL:
            dist_cells[idx] = 0
            queue.append(idx)
    while queue:
        cur = queue.popleft()
        d = dist_cells[cur]
        if d >= max_halo_cells:
            continue
        cx, cy = cur % w, cur // w
        nd = d + 1
        if cx > 0 and dist_cells[cur - 1] < 0:
            dist_cells[cur - 1] = nd
            queue.append(cur - 1)
        if cx + 1 < w and dist_cells[cur + 1] < 0:
            dist_cells[cur + 1] = nd
            queue.append(cur + 1)
        if cy > 0 and dist_cells[cur - w] < 0:
            dist_cells[cur - w] = nd
            queue.append(cur - w)
        if cy + 1 < h and dist_cells[cur + w] < 0:
            dist_cells[cur + w] = nd
            queue.append(cur + w)
    for idx in range(n):
        d = dist_cells[idx]
        if d <= 0 or data[idx] >= NAV2_COST_INSCRIBED:
            continue
        # Decay smoothly from 180 (1 cell from lethal) down toward 0 at halo boundary
        repulse = int(round(180.0 * math.exp(-0.85 * (d - 1))))
        if repulse > 0:
            merged = min(NAV2_COST_MAX_SOFT, data[idx] + repulse)
            if data[idx] == NAV2_COST_FREE and merged > 0:
                soft_count += 1
            data[idx] = merged

    map_digest = canonical_map_digest(
        published_grid,
        avoid=avoid,
        semantic_layers=semantic,
        map_id=map_id,
        map_revision=map_revision,
    )
    costmap_digest = _sha256_prefixed(
        _canonical_json(
            {
                "map_digest": map_digest,
                "frame": pub.frame,
                "width": pub.width,
                "height": pub.height,
                "resolution": round(float(pub.resolution), 6),
                "origin": [round(float(pub.ox), 6), round(float(pub.oy), 6), round(float(pub.yaw), 6)],
                "effective_radius_m": round(eff_radius, 4),
                "outside_live_free": bool(outside_live_free),
            }
        )
        + b"\x00CM\x00"
        + bytes(data)
    )
    return {
        "frame": pub.frame,
        "width": pub.width,
        "height": pub.height,
        "resolution": pub.resolution,
        "origin": [pub.ox, pub.oy, pub.yaw],
        "effective_radius_m": eff_radius,
        "data": list(data),
        "hard_lethal_count": hard_lethal,
        "soft_cost_count": soft_count,
        "map_digest": map_digest,
        "costmap_digest": costmap_digest,
    }


def _min_obstacle_clearance_at(point: tuple[float, float], pub: Grid, live: Grid, *, outside_live_free: bool) -> float:
    """Compute exact Euclidean clearance from point (x, y) to nearest occupied cell center (minus half cell)."""
    px, py = point
    best = float("inf")
    for g, ignore_unknown in ((pub, False), (live, outside_live_free)):
        res = g.resolution
        lx, ly = g.local([px, py])
        cx, cy = int(math.floor(lx)), int(math.floor(ly))
        # Search expanding window up to 2.5 m (25 cells at 0.1m) for exact nearest obstacle
        max_r = min(max(g.width, g.height), max(8, int(math.ceil(2.5 / res))))
        for ry in range(max(0, cy - max_r), min(g.height, cy + max_r + 1)):
            row_off = ry * g.width
            for rx in range(max(0, cx - max_r), min(g.width, cx + max_r + 1)):
                val = g.cells[row_off + rx]
                blocked = (val > 0) if ignore_unknown else (val != 0)
                if blocked:
                    ox, oy = g.center(row_off + rx)
                    d = max(0.0, math.hypot(px - ox, py - oy) - 0.5 * res)
                    if d < best:
                        best = d
    return best


def validate_candidate_path(
    poses: list[list[float]] | tuple[list[float], ...],
    *,
    published_grid: dict[str, Any],
    live_grid: dict[str, Any],
    bounds: list[float],
    vehicle_profile: dict[str, Any],
    start_pose: list[float],
    goal_pose: list[float],
    avoid: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    semantic: dict[str, Any] | None = None,
    allow_live_window: bool = False,
    outside_live_free: bool = False,
    start_tol_m: float = 0.25,
    goal_tol_m: float = 0.25,
    max_step_gap_m: float = 1.60,
    turning_radius_tol: float = 0.12,
    expected_frame: str | None = None,
    path_frame: str | None = None,
) -> dict[str, Any]:
    """Independently verify any candidate SE(2) path (ROAM or Nav2) against footprint, keepouts, semantics, and kinematics.

    Preserves native SE(2) pose triplets `[x, y, yaw]` and NEVER flattens them to XY to bypass
    orientation, turning-radius, or reverse-motion verification.
    """
    reject_codes: list[str] = []
    if semantic_hold_required(semantic):
        reject_codes.append("path.semantic_ttl_hold")
    pub = Grid(published_grid)
    live = Grid(live_grid)
    prof = validate_vehicle_profile(vehicle_profile)
    eff_radius = float(prof["footprint_radius_m"])
    min_r_req = float(prof["min_turning_radius_m"])
    can_rot = bool(prof["can_rotate_in_place"])
    allow_rev = bool(prof["allow_reverse"])
    req_goal_yaw = bool(prof["require_goal_yaw"])
    goal_yaw_tol = float(prof["goal_yaw_tolerance_rad"])
    min_step_req = float(prof.get("min_steppable", 0.0))

    if expected_frame and path_frame and path_frame != expected_frame:
        reject_codes.append("planner.frame_mismatch")
    if pub.frame != live.frame:
        reject_codes.append("planner.frame_mismatch")

    if not isinstance(poses, (list, tuple)) or len(poses) < 2:
        reject_codes.append("path.empty_or_too_short")
        return {
            "admitted": False,
            "reject_codes": sorted(set(reject_codes)),
            "pose_count": len(poses) if isinstance(poses, (list, tuple)) else 0,
            "length_m": 0.0,
            "min_clearance_m": 0.0,
            "start_error_m": None,
            "goal_error_m": None,
            "goal_yaw_error_rad": None,
            "min_turning_radius_m": None,
            "max_curvature_1pm": None,
            "has_in_place_rotation": False,
            "has_reverse_motion": False,
            "avoid_violations": 0,
            "steppable_violations": 0,
            "collision_samples": 0,
            "kinematically_feasible": False,
        }

    norm_poses: list[list[float]] = []
    has_explicit_yaw = True
    for raw in poses:
        if not isinstance(raw, (list, tuple)) or len(raw) not in (2, 3) or not all(finite(v) for v in raw):
            reject_codes.append("path.non_finite_pose")
            return {
                "admitted": False,
                "reject_codes": sorted(set(reject_codes)),
                "pose_count": len(poses),
                "length_m": 0.0,
                "min_clearance_m": 0.0,
                "start_error_m": None,
                "goal_error_m": None,
                "goal_yaw_error_rad": None,
                "min_turning_radius_m": None,
                "max_curvature_1pm": None,
                "has_in_place_rotation": False,
                "has_reverse_motion": False,
                "avoid_violations": 0,
                "steppable_violations": 0,
                "collision_samples": 0,
                "kinematically_feasible": False,
            }
        if len(raw) == 2:
            has_explicit_yaw = False
            norm_poses.append([float(raw[0]), float(raw[1])])
        else:
            norm_poses.append([float(raw[0]), float(raw[1]), wrap_angle(float(raw[2]))])

    if (not can_rot or req_goal_yaw) and not has_explicit_yaw:
        reject_codes.append("path.missing_pose_orientation")

    # Fill derived yaw ONLY for holonomic profiles that did not require explicit yaw
    se2_poses: list[list[float]] = []
    for i, p in enumerate(norm_poses):
        if len(p) == 3:
            se2_poses.append(p)
        else:
            if i + 1 < len(norm_poses):
                ang = math.atan2(norm_poses[i + 1][1] - p[1], norm_poses[i + 1][0] - p[0])
            else:
                ang = math.atan2(p[1] - norm_poses[i - 1][1], p[0] - norm_poses[i - 1][0])
            se2_poses.append([p[0], p[1], wrap_angle(ang)])

    sx, sy = float(start_pose[0]), float(start_pose[1])
    gx, gy = float(goal_pose[0]), float(goal_pose[1])
    start_err = math.hypot(se2_poses[0][0] - sx, se2_poses[0][1] - sy)
    goal_err = math.hypot(se2_poses[-1][0] - gx, se2_poses[-1][1] - gy)
    if start_err > start_tol_m:
        reject_codes.append("path.start_mismatch")
    if goal_err > goal_tol_m:
        reject_codes.append("path.goal_mismatch")

    goal_yaw_err = None
    if len(goal_pose) >= 3 and finite(goal_pose[2]):
        goal_yaw_err = abs(wrap_angle(se2_poses[-1][2] - float(goal_pose[2])))
        if req_goal_yaw and goal_yaw_err > goal_yaw_tol:
            reject_codes.append("kinematics.goal_yaw_violated")

    if not can_rot and len(start_pose) >= 3 and finite(start_pose[2]):
        start_yaw_err = abs(wrap_angle(se2_poses[0][2] - float(start_pose[2])))
        if start_yaw_err > max(goal_yaw_tol, 0.35):
            reject_codes.append("kinematics.start_yaw_violated")

    # Dense footprint, bounds, keepout, semantic, and continuity verification
    x0, y0, x1, y1 = (float(v) for v in bounds)
    sem_active = semantic is not None and not semantic.get("stale", False)
    pub_clear, _ = clearance_mask(pub, eff_radius)
    if outside_live_free:
        live_pos_cells = [100 if c > 0 else 0 for c in live.cells]
        live_clear, _ = clearance_mask(
            Grid(
                dict(
                    frame=live.frame,
                    width=live.width,
                    height=live.height,
                    resolution=live.resolution,
                    origin=[live.ox, live.oy, live.yaw],
                    cells=live_pos_cells,
                )
            ),
            eff_radius,
        )
    else:
        live_clear, _ = clearance_mask(live, eff_radius)

    avoid_circles = [
        (float(r["center"][0]), float(r["center"][1]), float(r["radius"]) + eff_radius)
        for r in (avoid or ())
    ]

    length_m = 0.0
    collision_samples = 0
    avoid_violations = 0
    steppable_violations = 0
    bounds_violations = 0
    min_clearance = float("inf")
    max_seg = 0.0

    def _check_sample(pt: tuple[float, float]) -> None:
        nonlocal collision_samples, avoid_violations, steppable_violations, bounds_violations, min_clearance
        px, py = pt
        if not (x0 + eff_radius - 1e-6 <= px <= x1 - eff_radius + 1e-6 and y0 + eff_radius - 1e-6 <= py <= y1 - eff_radius + 1e-6):
            bounds_violations += 1
        for ax, ay, ar in avoid_circles:
            if math.hypot(px - ax, py - ay) < ar - 1e-6:
                avoid_violations += 1
                break
        pi = pub.index([px, py])
        li = live.index([px, py])
        pub_ok = pi >= 0 and bool(pub_clear[pi])
        live_ok = (bool(live_clear[li]) if li >= 0 else bool(allow_live_window and outside_live_free))
        if not (pub_ok and live_ok):
            collision_samples += 1
        if sem_active and semantic is not None and 0 <= pi < len(semantic["risk"]):
            eff_min_step = max(float(semantic.get("min_steppable", 0.0)), min_step_req)
            sem_ok = monotonic_cell_admitted(
                True,
                risk=semantic["risk"][pi],
                traversable=semantic["traversable"][pi],
                steppable=semantic["steppable"][pi] if "steppable" in semantic else 1.0,
                stale=False,
                risk_block=semantic["risk_block"],
                min_traversable=semantic["min_traversable"],
                min_steppable=eff_min_step,
            )
            if not sem_ok:
                steppable_violations += 1
        clr = _min_obstacle_clearance_at((px, py), pub, live, outside_live_free=outside_live_free)
        if clr < min_clearance:
            min_clearance = clr

    sample_step_m = max(0.03, min(0.08, 0.5 * pub.resolution))
    _check_sample((se2_poses[0][0], se2_poses[0][1]))
    for a, b in zip(se2_poses, se2_poses[1:]):
        ds = math.hypot(b[0] - a[0], b[1] - a[1])
        length_m += ds
        if ds > max_seg:
            max_seg = ds
        if ds > max_step_gap_m:
            reject_codes.append("path.discontinuous_step")
        steps = max(1, int(math.ceil(ds / sample_step_m)))
        for k in range(1, steps + 1):
            t = k / steps
            _check_sample((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))

    if bounds_violations > 0:
        reject_codes.append("path.out_of_bounds")
    if avoid_violations > 0:
        reject_codes.append("path.keepout_violation")
    if steppable_violations > 0:
        reject_codes.append("path.semantic_hard_violation")
    if collision_samples > 0:
        reject_codes.append("path.footprint_collision")

    # Independent kinematic feasibility verification (in-place rotation, reverse, turning radius)
    has_in_place_rot = False
    has_reverse = False
    max_curvature = 0.0
    non_trivial_segs: list[tuple[float, float, float, float]] = []  # (ds, seg_heading, yaw_start, yaw_end)

    for a, b in zip(se2_poses, se2_poses[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        ds = math.hypot(dx, dy)
        dyaw = abs(wrap_angle(b[2] - a[2]))
        if ds < 0.02:
            if dyaw > 0.15:
                has_in_place_rot = True
            continue
        seg_h = math.atan2(dy, dx)
        non_trivial_segs.append((ds, seg_h, a[2], b[2]))
        # Check reverse motion using midpoint pose heading vs displacement vector
        mid_yaw = wrap_angle(a[2] + 0.5 * wrap_angle(b[2] - a[2]))
        align = math.cos(wrap_angle(seg_h - mid_yaw))
        if align < -0.25:
            has_reverse = True
        # Curvature from pose yaw change over segment arc length
        kappa_pose = dyaw / ds
        if kappa_pose > max_curvature:
            max_curvature = kappa_pose

    # Also check geometric polyline turning curvature across adjacent segments (catches sharp kinks!)
    for (ds1, h1, _, _), (ds2, h2, _, _) in zip(non_trivial_segs, non_trivial_segs[1:]):
        dtheta = abs(wrap_angle(h2 - h1))
        if dtheta > 0.785 and min(ds1, ds2) < 0.25:  # > 45 deg sharp kink over short chord
            has_in_place_rot = True
        if dtheta > 2.356:  # > 135 deg cusp reversal
            has_reverse = True
        s_avg = 0.5 * (ds1 + ds2)
        if s_avg > 1e-4:
            kappa_geom = (2.0 * math.sin(min(math.pi, dtheta) * 0.5)) / s_avg
            if kappa_geom > max_curvature:
                max_curvature = kappa_geom

    min_turning_radius = (1.0 / max_curvature) if max_curvature > 1e-6 else float("inf")
    if not can_rot and has_in_place_rot:
        reject_codes.append("kinematics.in_place_rotation_forbidden")
    if not allow_rev and has_reverse:
        reject_codes.append("kinematics.undeclared_reverse")
    if min_r_req > 0.05 and min_turning_radius < min_r_req * (1.0 - turning_radius_tol):
        reject_codes.append("kinematics.turning_radius_violated")

    kin_codes = {
        "kinematics.in_place_rotation_forbidden",
        "kinematics.undeclared_reverse",
        "kinematics.turning_radius_violated",
        "kinematics.goal_yaw_violated",
        "kinematics.start_yaw_violated",
        "path.missing_pose_orientation",
    }
    uniq_codes = sorted(set(reject_codes))
    kinematically_feasible = not any(c in kin_codes for c in uniq_codes)

    return {
        "admitted": len(uniq_codes) == 0,
        "reject_codes": uniq_codes,
        "pose_count": len(se2_poses),
        "length_m": round(length_m, 4),
        "min_clearance_m": round(min_clearance, 4) if math.isfinite(min_clearance) else None,
        "start_error_m": round(start_err, 4),
        "goal_error_m": round(goal_err, 4),
        "goal_yaw_error_rad": round(goal_yaw_err, 4) if goal_yaw_err is not None else None,
        "min_turning_radius_m": round(min_turning_radius, 4) if math.isfinite(min_turning_radius) else None,
        "max_curvature_1pm": round(max_curvature, 4),
        "has_in_place_rotation": has_in_place_rot,
        "has_reverse_motion": has_reverse,
        "avoid_violations": avoid_violations,
        "steppable_violations": steppable_violations,
        "collision_samples": collision_samples,
        "bounds_violations": bounds_violations,
        "kinematically_feasible": kinematically_feasible,
    }


def build_planner_receipt(
    *,
    backend_id: str,
    backend_version: str,
    planner_id: str,
    correlation_id: str,
    map_ref: dict[str, Any],
    elapsed_ms: float,
    native_poses: list[list[float]] | None = None,
    validation: dict[str, Any] | None = None,
    costmap_digest: str | None = None,
    loaded_map_digest: str | None = None,
    fallback_used: bool = False,
    fallback_from: str | None = None,
    backend_error_code: str | None = None,
    vehicle_profile_id: str = "lingao_wheeled",
) -> dict[str, Any]:
    """Build an auditable read-only planner receipt preserving native SE(2) poses and provenance."""
    return {
        "schema_version": 1,
        "contract_version": CONTRACT_VERSION,
        "read_only": True,
        "backend_id": backend_id,
        "backend_version": backend_version,
        "planner_id": planner_id,
        "vehicle_profile_id": vehicle_profile_id,
        "correlation_id": correlation_id,
        "map_ref": {
            **map_ref,
            **({"costmap_digest": costmap_digest} if costmap_digest else {}),
            **({"loaded_map_digest": loaded_map_digest} if loaded_map_digest else {}),
        },
        "elapsed_ms": round(float(elapsed_ms), 3),
        "native_poses": native_poses or [],
        "validation": validation,
        "fallback_used": bool(fallback_used),
        "fallback_from": fallback_from,
        "backend_error_code": backend_error_code,
    }
