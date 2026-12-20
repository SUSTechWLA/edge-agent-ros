"""Deterministic zero-rclpy SE(2) Ackermann Hybrid-A* planner & bicycle-model tracking fixture (SDD-097).

Provides:
1. `plan_ackermann_se2`: forward-only (Dubins) or bidirectional (Reeds-Shepp) SE(2) Hybrid-A*
   respecting `min_turning_radius_m`, `can_rotate_in_place=False`, `allow_reverse`, `goal_yaw_rad`,
   and ROAM `route_admission` swept-footprint clearance.
2. `simulate_ackermann_bicycle`: independent kinematic bicycle-model closed-loop tracking fixture
   with hard steering-angle saturation `|delta| <= atan(L / R_min)` and `v >= 0` (when reverse is
   disallowed) to independently verify swept-footprint safety, zero in-place rotation, curvature,
   and final heading convergence on any SE(2) candidate path (ROAM or Nav2 SmacPlannerHybrid).
"""
from __future__ import annotations

import heapq
import math
from typing import Any, Callable

from edge_contracts.nav2_planner import (
    validate_candidate_path,
    validate_vehicle_profile,
    wrap_angle,
)
from edge_contracts.occupancy import Grid


def _dubins_step(x: float, y: float, yaw: float, ds: float, kappa: float) -> tuple[float, float, float]:
    """Exact kinematic bicycle arc integration over arc length ds with constant curvature kappa."""
    if abs(kappa) < 1e-7:
        return x + ds * math.cos(yaw), y + ds * math.sin(yaw), wrap_angle(yaw)
    d_yaw = ds * kappa
    nx = x + (math.sin(yaw + d_yaw) - math.sin(yaw)) / kappa
    ny = y - (math.cos(yaw + d_yaw) - math.cos(yaw)) / kappa
    return nx, ny, wrap_angle(yaw + d_yaw)


def _segment_safe(
    x0: float,
    y0: float,
    yaw0: float,
    ds: float,
    kappa: float,
    grid: Grid,
    admitted: Callable[[int], bool],
    substeps: int = 5,
) -> bool:
    for k in range(1, substeps + 1):
        px, py, _ = _dubins_step(x0, y0, yaw0, ds * (k / substeps), kappa)
        idx = grid.index([px, py])
        if idx < 0 or not admitted(idx):
            return False
    return True


def _analytic_dubins_arc_to_goal(
    x: float,
    y: float,
    yaw: float,
    gx: float,
    gy: float,
    gyaw: float,
    min_r: float,
    grid: Grid,
    admitted: Callable[[int], bool],
    yaw_tol: float,
    goal_tol: float,
) -> list[list[float]] | None:
    """Try a single smooth constant-curvature forward arc + short straight to snap cleanly to goal SE(2)."""
    dx, dy = gx - x, gy - y
    dist = math.hypot(dx, dy)
    if dist < 1e-4 or dist > 3.0 * min_r:
        return None
    # Local frame of current pose
    c, s = math.cos(yaw), math.sin(yaw)
    lx = c * dx + s * dy
    ly = -s * dx + c * dy
    if lx <= 0.05:
        return None
    # Curvature of circular arc passing from (0,0,heading=0) through (lx, ly)
    kappa = (2.0 * ly) / max(1e-6, lx * lx + ly * ly)
    if abs(kappa) > (1.0 / min_r) * 0.98:
        return None
    if abs(kappa) < 1e-5:
        arc_len = lx
        end_yaw = yaw
    else:
        r = 1.0 / abs(kappa)
        theta = math.atan2(abs(ly), lx) * 2.0
        arc_len = r * theta
        end_yaw = wrap_angle(yaw + (theta if kappa > 0 else -theta))
    if abs(wrap_angle(end_yaw - gyaw)) > yaw_tol * 0.9:
        return None
    n_steps = max(2, int(math.ceil(arc_len / max(0.12, grid.resolution * 1.5))))
    pts: list[list[float]] = []
    cx, cy, cyaw = x, y, yaw
    step_ds = arc_len / n_steps
    for _ in range(n_steps):
        if not _segment_safe(cx, cy, cyaw, step_ds, kappa, grid, admitted, substeps=4):
            return None
        cx, cy, cyaw = _dubins_step(cx, cy, cyaw, step_ds, kappa)
        pts.append([round(cx, 4), round(cy, 4), round(cyaw, 5)])
    if math.hypot(cx - gx, cy - gy) > goal_tol:
        return None
    return pts


def plan_ackermann_se2(
    grid: Grid,
    admitted: Callable[[int], bool],
    start_pose: list[float],
    goal_pose: list[float],
    vehicle_profile: dict[str, Any],
    *,
    cost_fn: Callable[[int], float] | None = None,
    max_expansions: int = 18000,
) -> list[list[float]] | None:
    """Plan a curvature-feasible SE(2) path for an Ackermann chassis over the admitted ROAM grid.

    Returns a dense list of `[x, y, yaw]` poses or `None` if no kinematically feasible path exists.
    """
    prof = validate_vehicle_profile(vehicle_profile)
    min_r = max(0.25, float(prof["min_turning_radius_m"]))
    allow_reverse = bool(prof["allow_reverse"])
    req_goal_yaw = bool(prof["require_goal_yaw"])
    yaw_tol = float(prof["goal_yaw_tolerance_rad"]) if req_goal_yaw else math.pi

    sx, sy, syaw = float(start_pose[0]), float(start_pose[1]), wrap_angle(float(start_pose[2]))
    gx, gy, gyaw = float(goal_pose[0]), float(goal_pose[1]), wrap_angle(float(goal_pose[2]))
    s_idx, g_idx = grid.index([sx, sy]), grid.index([gx, gy])
    if s_idx < 0 or g_idx < 0 or not admitted(s_idx) or not admitted(g_idx):
        return None

    # Discretization tuned to stay fast (<30 ms) while honoring R_min cleanly
    xy_bin = max(0.18, min(0.30, grid.resolution * 2.0))
    n_yaw_bins = 24
    yaw_bin_rad = (2.0 * math.pi) / n_yaw_bins
    step_m = max(0.28, min(0.45, min_r * 0.30))
    # Leave ~6% safety headroom on turning radius so discrete chord curvature stays strictly >= min_r
    max_kappa = 1.0 / (min_r * 1.06)
    curvatures = (-max_kappa, -0.5 * max_kappa, 0.0, 0.5 * max_kappa, max_kappa)
    directions = (1.0, -1.0) if allow_reverse else (1.0,)
    goal_pos_tol = max(0.20, min(0.24, step_m * 0.65))

    def _key(px: float, py: float, pyaw: float) -> tuple[int, int, int]:
        ix = int(math.floor((px - grid.ox) / xy_bin))
        iy = int(math.floor((py - grid.oy) / xy_bin))
        ih = int(math.floor((wrap_angle(pyaw) + math.pi) / yaw_bin_rad)) % n_yaw_bins
        return ix, iy, ih

    def _heuristic(px: float, py: float, pyaw: float) -> float:
        d = math.hypot(gx - px, gy - py)
        if req_goal_yaw and d < 2.2 * min_r:
            ang_diff = abs(wrap_angle(gyaw - pyaw))
            return max(d, min_r * ang_diff * 0.65)
        return d

    start_k = _key(sx, sy, syaw)
    g_score: dict[tuple[int, int, int], float] = {start_k: 0.0}
    parent: dict[tuple[int, int, int], tuple[tuple[int, int, int] | None, list[list[float]]]] = {
        start_k: (None, [[sx, sy, syaw]])
    }
    state_at: dict[tuple[int, int, int], tuple[float, float, float, float]] = {
        start_k: (sx, sy, syaw, 1.0)
    }
    heap: list[tuple[float, int, tuple[int, int, int]]] = [(_heuristic(sx, sy, syaw), 0, start_k)]
    tie = 1
    expanded = 0

    def _reconstruct(node_k: tuple[int, int, int], tail: list[list[float]] | None = None) -> list[list[float]]:
        chunks: list[list[list[float]]] = []
        cur: tuple[int, int, int] | None = node_k
        while cur is not None:
            prev, seg = parent[cur]
            chunks.append(seg)
            cur = prev
        chunks.reverse()
        out: list[list[float]] = []
        for ch in chunks:
            for pt in ch:
                if not out or math.hypot(pt[0] - out[-1][0], pt[1] - out[-1][1]) > 1e-5:
                    out.append(pt)
        if tail:
            for pt in tail:
                if not out or math.hypot(pt[0] - out[-1][0], pt[1] - out[-1][1]) > 1e-5:
                    out.append(pt)
        return out

    # Precompute small clearance repulsion field (2-cell halo) so Ackermann SE(2) routes stay centered
    # in wide bypass corridors rather than hugging obstacle corners during pure-pursuit tracking.
    w_g, h_g = grid.width, grid.height
    n_g = w_g * h_g
    obs_dist = [3] * n_g
    import collections as _collections
    _q: _collections.deque[int] = _collections.deque()
    for _i in range(n_g):
        if not admitted(_i):
            obs_dist[_i] = 0
            _q.append(_i)
    while _q:
        _c = _q.popleft()
        _d = obs_dist[_c]
        if _d >= 2:
            continue
        _cx, _cy = _c % w_g, _c // w_g
        _nd = _d + 1
        if _cx > 0 and obs_dist[_c - 1] > _nd:
            obs_dist[_c - 1] = _nd
            _q.append(_c - 1)
        if _cx + 1 < w_g and obs_dist[_c + 1] > _nd:
            obs_dist[_c + 1] = _nd
            _q.append(_c + 1)
        if _cy > 0 and obs_dist[_c - w_g] > _nd:
            obs_dist[_c - w_g] = _nd
            _q.append(_c - w_g)
        if _cy + 1 < h_g and obs_dist[_c + w_g] > _nd:
            obs_dist[_c + w_g] = _nd
            _q.append(_c + w_g)

    while heap and expanded < max_expansions:
        _, _, cur_k = heapq.heappop(heap)
        cx, cy, cyaw, cdir = state_at[cur_k]
        cur_g = g_score[cur_k]
        expanded += 1

        dist_goal = math.hypot(gx - cx, gy - cy)
        yaw_err = abs(wrap_angle(cyaw - gyaw))
        if dist_goal <= goal_pos_tol and (not req_goal_yaw or yaw_err <= yaw_tol):
            return _reconstruct(cur_k)

        # Analytic shot when within 2.5 * R_min for exact smooth goal arrival
        if dist_goal <= 2.6 * min_r and expanded % 4 == 1:
            shot = _analytic_dubins_arc_to_goal(
                cx, cy, cyaw, gx, gy, gyaw, min_r * 1.06, grid, admitted, yaw_tol, goal_pos_tol
            )
            if shot is not None:
                return _reconstruct(cur_k, tail=shot)

        for direction in directions:
            ds = step_m * direction
            for kappa in curvatures:
                if not _segment_safe(cx, cy, cyaw, ds, kappa, grid, admitted, substeps=8):
                    continue
                mx, my, myaw = _dubins_step(cx, cy, cyaw, 0.5 * ds, kappa)
                nx, ny, nyaw = _dubins_step(cx, cy, cyaw, ds, kappa)
                # Also verify linear sub-chords so polyline validation matches arc safety
                chord_ok = True
                for pa, pb in (((cx, cy), (mx, my)), ((mx, my), (nx, ny))):
                    for k in range(1, 5):
                        t = k / 4.0
                        ci = grid.index([pa[0] + (pb[0] - pa[0]) * t, pa[1] + (pb[1] - pa[1]) * t])
                        if ci < 0 or not admitted(ci):
                            chord_ok = False
                            break
                    if not chord_ok:
                        break
                if not chord_ok:
                    continue
                n_idx = grid.index([nx, ny])
                if n_idx < 0 or not admitted(n_idx):
                    continue
                nk = _key(nx, ny, nyaw)
                cell_mult = cost_fn(n_idx) if cost_fn is not None else 1.0
                if obs_dist[n_idx] == 1:
                    cell_mult *= 2.4
                elif obs_dist[n_idx] == 2:
                    cell_mult *= 1.35
                steer_pen = 1.0 + 0.12 * (abs(kappa) / max_kappa)
                rev_pen = 1.8 if direction < 0 else 1.0
                switch_pen = 0.6 if direction != cdir else 0.0
                ng = cur_g + abs(ds) * cell_mult * steer_pen * rev_pen + switch_pen
                if ng + 1e-6 < g_score.get(nk, float("inf")):
                    g_score[nk] = ng
                    state_at[nk] = (nx, ny, nyaw, direction)
                    parent[nk] = (cur_k, [[round(mx, 4), round(my, 4), round(myaw, 5)],
                                          [round(nx, 4), round(ny, 4), round(nyaw, 5)]])
                    heapq.heappush(heap, (ng + _heuristic(nx, ny, nyaw), tie, nk))
                    tie += 1
    return None


def simulate_ackermann_bicycle(
    poses: list[list[float]],
    *,
    published_grid: dict[str, Any],
    live_grid: dict[str, Any],
    bounds: list[float],
    vehicle_profile: dict[str, Any],
    start_pose: list[float],
    goal_pose: list[float],
    avoid: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    semantic: dict[str, Any] | None = None,
    dt_s: float = 0.05,
    max_time_s: float = 45.0,
) -> dict[str, Any]:
    """Independent kinematic bicycle-model closed-loop tracking simulation for Ackermann UGV (SDD-097 AC-6).

    Integrates x_dot = v*cos(yaw), y_dot = v*sin(yaw), yaw_dot = (v / L) * tan(delta)
    with hard steering clamp |delta| <= atan(L / min_turning_radius_m) and v >= 0 when reverse
    is disallowed. Never moves any real robot; returns independent trajectory & validation proof.
    """
    prof = validate_vehicle_profile(vehicle_profile)
    L = float(prof["wheelbase_m"])
    min_r = max(0.25, float(prof["min_turning_radius_m"]))
    max_delta = math.atan2(L, min_r)
    v_nom = min(0.75, float(prof.get("max_linear_mps", 0.85)))
    lookahead_m = max(0.55, min(1.10, min_r * 0.70))

    if not poses or len(poses) < 2:
        return {
            "simulated": False,
            "reached": False,
            "reason": "empty_reference_path",
            "trajectory": [],
            "validation": None,
        }

    x, y, yaw = float(start_pose[0]), float(start_pose[1]), wrap_angle(float(start_pose[2]))
    gx, gy, gyaw = float(goal_pose[0]), float(goal_pose[1]), wrap_angle(float(goal_pose[2]))
    trajectory: list[list[float]] = [[round(x, 4), round(y, 4), round(yaw, 5)]]

    max_abs_delta = 0.0
    max_abs_kappa = 0.0
    min_v = float("inf")
    in_place_steps = 0
    reverse_steps = 0
    ref_idx = 0
    n_ref = len(poses)
    t = 0.0
    reached = False

    while t < max_time_s:
        dist_goal = math.hypot(gx - x, gy - y)
        if dist_goal <= 0.22 and (not prof["require_goal_yaw"] or abs(wrap_angle(yaw - gyaw)) <= prof["goal_yaw_tolerance_rad"]):
            reached = True
            break

        # Advance nearest reference index monotonically
        while ref_idx + 1 < n_ref:
            d0 = math.hypot(poses[ref_idx][0] - x, poses[ref_idx][1] - y)
            d1 = math.hypot(poses[ref_idx + 1][0] - x, poses[ref_idx + 1][1] - y)
            if d1 <= d0 + 0.02:
                ref_idx += 1
            else:
                break

        # Find lookahead target along path
        tgt_idx = ref_idx
        while tgt_idx + 1 < n_ref and math.hypot(poses[tgt_idx][0] - x, poses[tgt_idx][1] - y) < lookahead_m:
            tgt_idx += 1
        tx, ty = float(poses[tgt_idx][0]), float(poses[tgt_idx][1])
        ld = max(0.15, math.hypot(tx - x, ty - y))
        alpha = wrap_angle(math.atan2(ty - y, tx - x) - yaw)
        # Pure-pursuit curvature kappa = 2*sin(alpha)/Ld, strictly clamped by mechanical steering stop
        kappa_cmd = (2.0 * math.sin(alpha)) / ld
        delta = max(-max_delta, min(max_delta, math.atan(L * kappa_cmd)))
        kappa_eff = math.tan(delta) / L

        # Forward-only speed profile with gentle slowdown near goal
        v = min(v_nom, max(0.16, dist_goal * 1.2))
        if not prof["allow_reverse"]:
            v = max(0.0, v)

        # Integrate exact bicycle kinematics
        yaw_dot = v * kappa_eff
        x += v * math.cos(yaw) * dt_s
        y += v * math.sin(yaw) * dt_s
        yaw = wrap_angle(yaw + yaw_dot * dt_s)
        t += dt_s

        max_abs_delta = max(max_abs_delta, abs(delta))
        max_abs_kappa = max(max_abs_kappa, abs(kappa_eff))
        min_v = min(min_v, v)
        if v < -1e-6:
            reverse_steps += 1
        if abs(v) < 1e-4 and abs(yaw_dot) > 1e-3:
            in_place_steps += 1

        if math.hypot(x - trajectory[-1][0], y - trajectory[-1][1]) >= 0.08:
            trajectory.append([round(x, 4), round(y, 4), round(yaw, 5)])

    if math.hypot(x - trajectory[-1][0], y - trajectory[-1][1]) > 1e-4:
        trajectory.append([round(x, 4), round(y, 4), round(yaw, 5)])

    validation = validate_candidate_path(
        trajectory,
        published_grid=published_grid,
        live_grid=live_grid,
        bounds=bounds,
        vehicle_profile=prof,
        start_pose=start_pose,
        goal_pose=goal_pose,
        avoid=avoid,
        semantic=semantic,
        turning_radius_tol=0.05,
    )
    return {
        "simulated": True,
        "plant_model": "kinematic_bicycle_ackermann_sim",
        "reached": reached and validation["admitted"],
        "sim_time_s": round(t, 2),
        "final_pose": [round(x, 4), round(y, 4), round(yaw, 5)],
        "final_position_error_m": round(math.hypot(gx - x, gy - y), 4),
        "final_yaw_error_rad": round(abs(wrap_angle(yaw - gyaw)), 4),
        "max_steering_angle_rad": round(max_abs_delta, 4),
        "steering_limit_rad": round(max_delta, 4),
        "executed_min_turning_radius_m": round(1.0 / max_abs_kappa, 4) if max_abs_kappa > 1e-6 else None,
        "in_place_rotation_steps": in_place_steps,
        "reverse_steps": reverse_steps,
        "min_velocity_mps": round(min_v, 4) if math.isfinite(min_v) else 0.0,
        "trajectory_points": len(trajectory),
        "trajectory": trajectory,
        "validation": validation,
        "physical_execution_signed_off": False,
        "pending_hardware_note": (
            "NavigatePath.action and SubmitMission.srv only carry geometry_msgs/Point; "
            "real Ackermann vehicle closed-loop execution and braking witness require future SE(2) contract extension."
        ),
    }
