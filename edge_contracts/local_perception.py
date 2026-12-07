"""Short-TTL local obstacle perception, LiDAR dynamic cluster tracking, and monotonic avoidance (SDD-079).

Stdlib-only contract module guaranteeing:
  1. Strict separation from persistent global maps (`persist_to_global_map=False`, TTL <= 5.0 s),
  2. Zero-LLM deterministic 2D LiDAR cluster tracking separating dynamic moving obstacles from static obstacles,
  3. Monotonic safety iron law: local semantic hazards ONLY raise risk and NEVER overwrite geometric occupancy,
  4. Deterministic avoidance action output (`CLEAR` / `REPLAN_AROUND` / `YIELD_WAIT` / `EMERGENCY_STOP`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

MAX_LOCAL_OBSTACLES = 64
DEFAULT_LOCAL_TTL_S = 2.0
MAX_LOCAL_TTL_S = 5.0

# Avoidance profiles for real-time local hazards (never written into global persistent maps).
LOCAL_HAZARD_PROFILES: dict[str, dict[str, Any]] = {
    "person": {
        "dynamic": True,
        "risk": 0.95,
        "inflate_m": 0.45,
        "preferred_action": "YIELD_WAIT",
        "ttl_s": 2.0,
    },
    "cart": {
        "dynamic": True,
        "risk": 0.95,
        "inflate_m": 0.50,
        "preferred_action": "YIELD_WAIT",
        "ttl_s": 2.0,
    },
    "vehicle": {
        "dynamic": True,
        "risk": 0.98,
        "inflate_m": 0.60,
        "preferred_action": "YIELD_WAIT",
        "ttl_s": 2.0,
    },
    "pet": {
        "dynamic": True,
        "risk": 0.95,
        "inflate_m": 0.45,
        "preferred_action": "YIELD_WAIT",
        "ttl_s": 1.8,
    },
    "dynamic_moving": {
        "dynamic": True,
        "risk": 0.92,
        "inflate_m": 0.40,
        "preferred_action": "YIELD_WAIT",
        "ttl_s": 1.8,
    },
    "glass_door": {
        "dynamic": False,
        "risk": 0.98,
        "inflate_m": 0.35,
        "preferred_action": "REPLAN_AROUND",
        "ttl_s": 3.0,
    },
    "glass_wall": {
        "dynamic": False,
        "risk": 0.98,
        "inflate_m": 0.35,
        "preferred_action": "REPLAN_AROUND",
        "ttl_s": 3.0,
    },
    "stairs_down": {
        "dynamic": False,
        "risk": 1.00,
        "inflate_m": 0.45,
        "preferred_action": "EMERGENCY_STOP",
        "ttl_s": 3.0,
    },
    "drop_off": {
        "dynamic": False,
        "risk": 1.00,
        "inflate_m": 0.45,
        "preferred_action": "EMERGENCY_STOP",
        "ttl_s": 3.0,
    },
    "wet_floor": {
        "dynamic": False,
        "risk": 0.80,
        "inflate_m": 0.30,
        "preferred_action": "REPLAN_AROUND",
        "ttl_s": 3.0,
    },
    "cable": {
        "dynamic": False,
        "risk": 0.82,
        "inflate_m": 0.25,
        "preferred_action": "REPLAN_AROUND",
        "ttl_s": 3.0,
    },
    "static_obstacle": {
        "dynamic": False,
        "risk": 0.88,
        "inflate_m": 0.25,
        "preferred_action": "REPLAN_AROUND",
        "ttl_s": 2.0,
    },
    "temporary_box": {
        "dynamic": False,
        "risk": 0.90,
        "inflate_m": 0.28,
        "preferred_action": "REPLAN_AROUND",
        "ttl_s": 2.5,
    },
}


def hazard_profile_for(category: str) -> dict[str, Any]:
    key = str(category or "").strip().casefold()
    return dict(LOCAL_HAZARD_PROFILES.get(key, LOCAL_HAZARD_PROFILES["static_obstacle"]))


@dataclass
class LocalObstacle:
    """Ephemeral local obstacle entry strictly confined to local avoidance (never global map)."""

    track_id: str
    category: str
    x_m: float
    y_m: float
    radius_m: float
    stamp_s: float
    vx_mps: float = 0.0
    vy_mps: float = 0.0
    confidence: float = 0.85
    ttl_s: float = DEFAULT_LOCAL_TTL_S
    source_kind: str = "lidar_cluster_tracker"
    frame: str = "odom"
    dynamic: bool = False
    risk: float = 0.88
    inflate_m: float = 0.25
    preferred_action: str = "REPLAN_AROUND"
    hits: int = 1
    persist_to_global_map: bool = field(default=False, init=False)

    def speed_mps(self) -> float:
        return math.hypot(self.vx_mps, self.vy_mps)

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_id": self.track_id,
            "category": self.category,
            "x_m": round(self.x_m, 3),
            "y_m": round(self.y_m, 3),
            "radius_m": round(self.radius_m, 3),
            "vx_mps": round(self.vx_mps, 3),
            "vy_mps": round(self.vy_mps, 3),
            "speed_mps": round(self.speed_mps(), 3),
            "confidence": round(self.confidence, 3),
            "stamp_s": round(self.stamp_s, 4),
            "ttl_s": round(self.ttl_s, 3),
            "source_kind": self.source_kind,
            "frame": self.frame,
            "dynamic": bool(self.dynamic),
            "risk": round(self.risk, 3),
            "inflate_m": round(self.inflate_m, 3),
            "preferred_action": self.preferred_action,
            "hits": int(self.hits),
            "persist_to_global_map": False,
        }


class LaserClusterTracker:
    """Deterministic 2D Euclidean LiDAR cluster tracker separating dynamic vs static near-field obstacles."""

    def __init__(
        self,
        *,
        max_range_m: float = 5.0,
        cluster_gap_m: float = 0.28,
        min_cluster_points: int = 3,
        match_gate_m: float = 0.65,
        dynamic_speed_mps: float = 0.20,
        track_ttl_s: float = 1.8,
        frame: str = "odom",
    ) -> None:
        self.max_range_m = max(0.5, float(max_range_m))
        self.cluster_gap_m = max(0.05, float(cluster_gap_m))
        self.min_cluster_points = max(2, int(min_cluster_points))
        self.match_gate_m = max(0.15, float(match_gate_m))
        self.dynamic_speed_mps = max(0.05, float(dynamic_speed_mps))
        self.track_ttl_s = max(0.3, min(float(track_ttl_s), MAX_LOCAL_TTL_S))
        self.frame = frame
        self._next_id = 1
        self._tracks: dict[str, LocalObstacle] = {}

    def reset(self) -> None:
        self._tracks.clear()

    def update_from_scan(
        self,
        *,
        ranges: list[float],
        angle_min: float,
        angle_increment: float,
        range_min: float,
        range_max: float,
        robot_pose: tuple[float, float, float],
        stamp_s: float,
    ) -> list[LocalObstacle]:
        """Cluster valid near-field rays in world/odom frame and update velocity tracks."""
        rx, ry, ryaw = float(robot_pose[0]), float(robot_pose[1]), float(robot_pose[2])
        c_yaw = math.cos(ryaw)
        s_yaw = math.sin(ryaw)
        max_r = min(self.max_range_m, float(range_max))
        min_r = max(0.08, float(range_min))

        pts: list[tuple[float, float]] = []
        for idx, val in enumerate(ranges):
            if not isinstance(val, (int, float)) or not math.isfinite(val):
                continue
            r = float(val)
            if r < min_r or r > max_r:
                continue
            ang = angle_min + idx * angle_increment
            lx = r * math.cos(ang)
            ly = r * math.sin(ang)
            wx = rx + c_yaw * lx - s_yaw * ly
            wy = ry + s_yaw * lx + c_yaw * ly
            pts.append((wx, wy))

        # 1D angular-order Euclidean clustering (fast O(N) on sorted LaserScan rays)
        clusters: list[list[tuple[float, float]]] = []
        cur: list[tuple[float, float]] = []
        for pt in pts:
            if not cur:
                cur = [pt]
            elif math.hypot(pt[0] - cur[-1][0], pt[1] - cur[-1][1]) <= self.cluster_gap_m:
                cur.append(pt)
            else:
                if len(cur) >= self.min_cluster_points:
                    clusters.append(cur)
                cur = [pt]
        if len(cur) >= self.min_cluster_points:
            clusters.append(cur)

        # Merge wrap-around cluster if first and last rays touch
        if len(clusters) >= 2:
            if math.hypot(clusters[0][0][0] - clusters[-1][-1][0], clusters[0][0][1] - clusters[-1][-1][1]) <= self.cluster_gap_m:
                clusters[0] = clusters[-1] + clusters[0]
                clusters.pop()

        # Drop expired tracks first
        expired = [tid for tid, tr in self._tracks.items() if (stamp_s - tr.stamp_s) > self.track_ttl_s]
        for tid in expired:
            del self._tracks[tid]

        measurements: list[tuple[float, float, float]] = []
        for cl in clusters:
            cx = sum(p[0] for p in cl) / len(cl)
            cy = sum(p[1] for p in cl) / len(cl)
            rad = max(0.08, min(1.5, max(math.hypot(p[0] - cx, p[1] - cy) for p in cl)))
            measurements.append((cx, cy, rad))

        matched_tids: set[str] = set()
        for cx, cy, rad in measurements:
            best_tid = None
            best_d = self.match_gate_m
            for tid, tr in self._tracks.items():
                if tid in matched_tids:
                    continue
                dt = max(0.0, stamp_s - tr.stamp_s)
                pred_x = tr.x_m + tr.vx_mps * min(dt, 0.5)
                pred_y = tr.y_m + tr.vy_mps * min(dt, 0.5)
                d = math.hypot(cx - pred_x, cy - pred_y)
                if d < best_d:
                    best_d = d
                    best_tid = tid
            if best_tid is not None:
                tr = self._tracks[best_tid]
                dt = stamp_s - tr.stamp_s
                if dt >= 0.04:
                    inst_vx = (cx - tr.x_m) / dt
                    inst_vy = (cy - tr.y_m) / dt
                    # Clamp unrealistic single-frame jumps
                    spd = math.hypot(inst_vx, inst_vy)
                    if spd > 4.0:
                        scale = 4.0 / spd
                        inst_vx *= scale
                        inst_vy *= scale
                    alpha = 0.55 if tr.hits <= 2 else 0.45
                    tr.vx_mps = (1.0 - alpha) * tr.vx_mps + alpha * inst_vx
                    tr.vy_mps = (1.0 - alpha) * tr.vy_mps + alpha * inst_vy
                tr.x_m = cx
                tr.y_m = cy
                tr.radius_m = 0.5 * tr.radius_m + 0.5 * rad
                tr.stamp_s = stamp_s
                tr.hits += 1
                is_dyn = tr.hits >= 2 and tr.speed_mps() >= self.dynamic_speed_mps
                cat = "dynamic_moving" if is_dyn else "static_obstacle"
                prof = hazard_profile_for(cat)
                tr.category = cat
                tr.dynamic = bool(prof["dynamic"])
                tr.risk = float(prof["risk"])
                tr.inflate_m = float(prof["inflate_m"])
                tr.preferred_action = str(prof["preferred_action"])
                tr.ttl_s = float(prof["ttl_s"])
                matched_tids.add(best_tid)
            elif len(self._tracks) < MAX_LOCAL_OBSTACLES:
                tid = f"trk-{self._next_id:04d}"
                self._next_id += 1
                prof = hazard_profile_for("static_obstacle")
                self._tracks[tid] = LocalObstacle(
                    track_id=tid,
                    category="static_obstacle",
                    x_m=cx,
                    y_m=cy,
                    radius_m=rad,
                    stamp_s=stamp_s,
                    ttl_s=float(prof["ttl_s"]),
                    source_kind="lidar_cluster_tracker",
                    frame=self.frame,
                    dynamic=False,
                    risk=float(prof["risk"]),
                    inflate_m=float(prof["inflate_m"]),
                    preferred_action=str(prof["preferred_action"]),
                    hits=1,
                )
                matched_tids.add(tid)

        return list(self._tracks.values())


class LocalObstacleLayer:
    """Short-TTL local obstacle store fusing deterministic LiDAR tracks + optional low-rate visual hazards."""

    def __init__(self, *, default_ttl_s: float = DEFAULT_LOCAL_TTL_S, max_entries: int = MAX_LOCAL_OBSTACLES) -> None:
        self.default_ttl_s = max(0.3, min(float(default_ttl_s), MAX_LOCAL_TTL_S))
        self.max_entries = max(8, min(int(max_entries), 256))
        self._entries: dict[str, LocalObstacle] = {}

    def upsert(self, obs: LocalObstacle) -> None:
        obs.ttl_s = max(0.2, min(float(obs.ttl_s or self.default_ttl_s), MAX_LOCAL_TTL_S))
        self._entries[obs.track_id] = obs
        if len(self._entries) > self.max_entries:
            oldest = min(self._entries.values(), key=lambda o: o.stamp_s)
            del self._entries[oldest.track_id]

    def upsert_visual_hazard(
        self,
        *,
        track_id: str,
        category: str,
        x_m: float,
        y_m: float,
        radius_m: float,
        stamp_s: float,
        vx_mps: float = 0.0,
        vy_mps: float = 0.0,
        confidence: float = 0.85,
        source_kind: str = "local_visual_detector",
        frame: str = "odom",
    ) -> LocalObstacle:
        prof = hazard_profile_for(category)
        obs = LocalObstacle(
            track_id=track_id,
            category=str(category).strip().casefold(),
            x_m=float(x_m),
            y_m=float(y_m),
            radius_m=max(0.08, float(radius_m)),
            stamp_s=float(stamp_s),
            vx_mps=float(vx_mps),
            vy_mps=float(vy_mps),
            confidence=max(0.0, min(1.0, float(confidence))),
            ttl_s=float(prof["ttl_s"]),
            source_kind=source_kind,
            frame=frame,
            dynamic=bool(prof["dynamic"]),
            risk=float(prof["risk"]),
            inflate_m=float(prof["inflate_m"]),
            preferred_action=str(prof["preferred_action"]),
        )
        self.upsert(obs)
        return obs

    def purge_expired(self, now_s: float) -> int:
        dead = [tid for tid, obs in self._entries.items() if (now_s - obs.stamp_s) > obs.ttl_s]
        for tid in dead:
            del self._entries[tid]
        return len(dead)

    def active(self, now_s: float) -> list[LocalObstacle]:
        self.purge_expired(now_s)
        return sorted(self._entries.values(), key=lambda o: o.track_id)


def evaluate_local_avoidance(
    obstacles: list[LocalObstacle],
    *,
    robot_pose: tuple[float, float, float],
    robot_vx_mps: float = 0.0,
    robot_radius_m: float = 0.30,
    stop_dist_m: float = 0.55,
    yield_dist_m: float = 1.85,
    yield_ttc_s: float = 3.0,
    replan_dist_m: float = 2.20,
) -> dict[str, Any]:
    """Deterministic local avoidance advisor: CLEAR / REPLAN_AROUND / YIELD_WAIT / EMERGENCY_STOP."""
    rx, ry, ryaw = float(robot_pose[0]), float(robot_pose[1]), float(robot_pose[2])
    rvx = float(robot_vx_mps) * math.cos(ryaw)
    rvy = float(robot_vx_mps) * math.sin(ryaw)
    hx, hy = math.cos(ryaw), math.sin(ryaw)

    action_rank = {"CLEAR": 0, "REPLAN_AROUND": 1, "YIELD_WAIT": 2, "EMERGENCY_STOP": 3}
    chosen_action = "CLEAR"
    chosen_reason = "no_blocking_local_obstacles"
    nearest_m = float("inf")
    min_ttc = float("inf")
    blocking_ids: list[str] = []

    for obs in obstacles:
        dx = obs.x_m - rx
        dy = obs.y_m - ry
        center_dist = math.hypot(dx, dy)
        edge_dist = max(0.0, center_dist - robot_radius_m - obs.radius_m)
        if edge_dist < nearest_m:
            nearest_m = edge_dist

        # Forward bearing check: ignore obstacles strictly behind us unless dangerously close
        forward_proj = (dx * hx + dy * hy) / max(center_dist, 1e-6)
        in_front_cone = forward_proj >= 0.25 or edge_dist <= stop_dist_m

        # Relative closing speed along line-of-sight (positive = approaching)
        ux = dx / max(center_dist, 1e-6)
        uy = dy / max(center_dist, 1e-6)
        closing_mps = (rvx - obs.vx_mps) * ux + (rvy - obs.vy_mps) * uy
        ttc_s = (edge_dist / closing_mps) if closing_mps > 0.08 else float("inf")
        if ttc_s < min_ttc:
            min_ttc = ttc_s

        cand_action = "CLEAR"
        cand_reason = ""
        if obs.preferred_action == "EMERGENCY_STOP" and in_front_cone and edge_dist <= 1.20:
            cand_action = "EMERGENCY_STOP"
            cand_reason = f"critical_local_hazard:{obs.category}"
        elif edge_dist <= stop_dist_m or (obs.dynamic and ttc_s <= 1.1):
            cand_action = "EMERGENCY_STOP"
            cand_reason = f"imminent_collision:{obs.category}"
        elif obs.dynamic and in_front_cone and (edge_dist <= yield_dist_m or ttc_s <= yield_ttc_s):
            cand_action = "YIELD_WAIT"
            cand_reason = f"dynamic_obstacle_yield:{obs.category}"
        elif in_front_cone and edge_dist <= replan_dist_m:
            cand_action = "REPLAN_AROUND"
            cand_reason = f"local_obstacle_replan:{obs.category}"

        if cand_action != "CLEAR":
            blocking_ids.append(obs.track_id)
            if action_rank[cand_action] > action_rank[chosen_action]:
                chosen_action = cand_action
                chosen_reason = cand_reason

    return {
        "action": chosen_action,
        "reason": chosen_reason,
        "nearest_obstacle_m": round(nearest_m, 3) if math.isfinite(nearest_m) else None,
        "min_ttc_s": round(min_ttc, 2) if math.isfinite(min_ttc) else None,
        "blocking_track_ids": blocking_ids,
        "active_count": len(obstacles),
        "dynamic_count": sum(1 for o in obstacles if o.dynamic),
        "static_count": sum(1 for o in obstacles if not o.dynamic),
        "persist_to_global_map": False,
    }


def apply_local_obstacles_to_risk_grid(
    grid_cells: list[int] | bytes,
    risk_layer: list[float],
    *,
    width: int,
    height: int,
    resolution: float,
    origin_x: float,
    origin_y: float,
    obstacles: list[LocalObstacle],
) -> list[float]:
    """Monotonically overlay ephemeral local obstacles onto a local risk grid.

    Iron law:
      1. NEVER lowers existing risk values (`out[i] >= risk_layer[i]`),
      2. NEVER marks geometrically occupied cells (`grid_cells[i] > 49`) as low-risk (`out[i] == 1.0`),
      3. Returns a new list without mutating global map artifacts.
    """
    n = width * height
    if len(grid_cells) != n or len(risk_layer) != n or resolution <= 0.0:
        raise ValueError("invalid_local_risk_grid_dimensions")
    out = [1.0 if int(grid_cells[i]) > 49 else max(0.0, min(1.0, float(risk_layer[i]))) for i in range(n)]
    inv_res = 1.0 / resolution

    for obs in obstacles:
        eff_r = max(0.05, obs.radius_m + obs.inflate_m)
        eff_r2 = eff_r * eff_r
        r_cells = int(math.ceil(eff_r * inv_res))
        gx = int(math.floor((obs.x_m - origin_x) * inv_res))
        gy = int(math.floor((obs.y_m - origin_y) * inv_res))
        y0 = max(0, gy - r_cells)
        y1 = min(height - 1, gy + r_cells)
        x0 = max(0, gx - r_cells)
        x1 = min(width - 1, gx + r_cells)
        obs_risk = max(0.0, min(1.0, float(obs.risk)))
        for cy in range(y0, y1 + 1):
            wy = origin_y + (cy + 0.5) * resolution
            dy2 = (wy - obs.y_m) ** 2
            row_off = cy * width
            for cx in range(x0, x1 + 1):
                wx = origin_x + (cx + 0.5) * resolution
                if (wx - obs.x_m) ** 2 + dy2 <= eff_r2:
                    idx = row_off + cx
                    if obs_risk > out[idx]:
                        out[idx] = obs_risk
    return out
