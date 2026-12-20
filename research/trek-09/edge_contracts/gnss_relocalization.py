"""All-condition FAST-LIVO2 + GNSS tight relocalization, structural scan matching, and SE(2) EKF fusion.

Pure Python standard library (Layer 0 `edge_contracts/`). Covers all 4 real-world regimes:
1. Barren outdoor open fields (weak LiDAR/visual features + GPS): GPS position seed + degeneracy gate +
   safe short-baseline active bootstrap + covariance-weighted SE(2) EKF with Mahalanobis spike rejection.
2. Structured outdoor areas (GPS + nearby walls/curbs): 0-motion GPS-seeded correlative scan-to-map lock.
3. GPS-denied indoor cold boot (NO_FIX + FAST-LIVO2 prior map): 0-motion multi-resolution correlative
   scan-to-map relocalization + online indoor drift clamping.
4. Indoor <-> outdoor transitions & open-field SLAM degeneration: `EpochContinuousOdomFuser` bridges
   FAST-LIVO2 jumps/dropouts seamlessly onto wheel-IMU increments with zero pose step.
"""
from __future__ import annotations

import array
from collections import deque
from dataclasses import dataclass, replace
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Iterable, Optional, Sequence

from edge_contracts.fast_grid_native import native_structural_match, structural_match_available
from edge_contracts.gnss_enu import (
    RtkGgaObservation,
    SE2Transform,
    blend_se2,
    lla_to_enu,
    wrap_angle,
)
from edge_contracts.occupancy import grid_cells_view


def _finite(v: Any) -> bool:
    return type(v) in (int, float) and math.isfinite(float(v))


def scan_ranges_to_base_points(
    ranges: Sequence[Optional[float]],
    *,
    angle_min: float = -math.pi,
    angle_increment: Optional[float] = None,
    scan_origin_x_m: float = 0.08,
    min_range_m: float = 0.25,
    max_range_m: float = 14.5,
    max_points: int = 180,
) -> list[tuple[float, float]]:
    """Convert LaserScan ranges (with NaN/None/inf for free/unobserved) into obstacle hits in base_foot."""
    n = len(ranges)
    if n <= 0:
        return []
    inc = float(angle_increment) if _finite(angle_increment) and float(angle_increment) > 0.0 else (2.0 * math.pi / n)
    stride = max(1, n // max(1, max_points))
    pts: list[tuple[float, float]] = []
    for i in range(0, n, stride):
        r = ranges[i]
        if r is None or not _finite(r):
            continue
        rf = float(r)
        if not (min_range_m <= rf < max_range_m - 0.05):
            continue
        ang = angle_min + i * inc
        pts.append((scan_origin_x_m + rf * math.cos(ang), rf * math.sin(ang)))
    return pts


@dataclass(frozen=True)
class ScanObservability:
    observable: bool
    reason: str
    hit_count: int
    active_sectors: int
    angular_spread_deg: float
    anisotropy_ratio: float


def evaluate_scan_observability(
    points_base: Sequence[tuple[float, float]],
    *,
    min_hits: int = 12,
    min_sectors: int = 2,
    min_spread_deg: float = 32.0,
) -> ScanObservability:
    """Detect barren open outdoor fields or featureless corridors before attempting static scan matching."""
    valid = [
        (float(x), float(y))
        for x, y in points_base
        if _finite(x) and _finite(y) and 0.25 <= math.hypot(x, y) <= 15.0
    ]
    n = len(valid)
    if n < min_hits:
        return ScanObservability(False, "degenerate_open_field", n, 0, 0.0, 0.0)

    num_sec = 12
    sec_counts = [0] * num_sec
    angles: list[float] = []
    ux_sum = uy_sum = 0.0
    c_xx = c_xy = c_yy = 0.0
    for x, y in valid:
        ang = math.atan2(y, x)
        angles.append(ang)
        s_idx = int(((ang + math.pi) / (2.0 * math.pi)) * num_sec) % num_sec
        sec_counts[s_idx] += 1
        d = max(1e-6, math.hypot(x, y))
        ux, uy = x / d, y / d
        ux_sum += ux
        uy_sum += uy
        c_xx += ux * ux
        c_xy += ux * uy
        c_yy += uy * uy

    active_sectors = sum(1 for c in sec_counts if c >= 2)
    angles.sort()
    max_gap = (2.0 * math.pi + angles[0]) - angles[-1]
    for a, b in zip(angles, angles[1:]):
        max_gap = max(max_gap, b - a)
    spread_deg = round(max(0.0, 360.0 - math.degrees(max_gap)), 2)

    mx, my = ux_sum / n, uy_sum / n
    s_xx = max(0.0, c_xx / n - mx * mx)
    s_yy = max(0.0, c_yy / n - my * my)
    s_xy = c_xy / n - mx * my
    trace = s_xx + s_yy
    det = max(0.0, s_xx * s_yy - s_xy * s_xy)
    disc = math.sqrt(max(0.0, 0.25 * trace * trace - det))
    lam_max = max(1e-6, 0.5 * trace + disc)
    lam_min = max(0.0, 0.5 * trace - disc)
    anisotropy = round(lam_min / lam_max, 4)

    if active_sectors < min_sectors or spread_deg < min_spread_deg or anisotropy < 0.035:
        return ScanObservability(False, "degenerate_open_field", n, active_sectors, spread_deg, anisotropy)
    return ScanObservability(True, "sufficient_geometry", n, active_sectors, spread_deg, anisotropy)


@dataclass(frozen=True)
class ScanMatchResult:
    admitted: bool
    reason: str
    map_x: float
    map_y: float
    map_yaw: float
    score: float
    inlier_ratio: float
    peak_ratio: float
    pos_std_m: float
    yaw_std_rad: float
    observability: ScanObservability
    elapsed_ms: float = 0.0


class StructuralScanMatcher:
    """Fast 2D Gaussian likelihood-field correlative matcher over FAST-LIVO2 structural occupancy grids."""

    def __init__(
        self,
        grid_dict: dict[str, Any],
        *,
        indoor_anchors: Optional[Sequence[Sequence[float]]] = None,
        blur_radius_cells: int = 4,
        sigma_m: float = 0.16,
    ) -> None:
        self.width = int(grid_dict["width"])
        self.height = int(grid_dict["height"])
        self.res = float(grid_dict["resolution"])
        origin = grid_dict.get("origin") or [0.0, 0.0, 0.0]
        self.ox = float(origin[0])
        self.oy = float(origin[1])
        self.frame = str(grid_dict.get("frame") or "map")
        raw_cells = grid_cells_view(grid_dict)
        if len(raw_cells) != self.width * self.height:
            raise ValueError("structural_grid_size_mismatch")
        self.free_mask = [c == 0 for c in raw_cells]
        self.likelihood = self._build_likelihood_field(raw_cells, blur_radius_cells, sigma_m)
        self._pad = max(16, min(160, int(math.ceil(28.0 / max(0.05, self.res)))))
        self._stride = self.width + 2 * self._pad
        self._padded_like = None
        if structural_match_available():
            # Native search clips at the original grid; avoid allocating a padded second grid.
            self.likelihood = array.array("d", self.likelihood)
            self.free_mask = bytes(self.free_mask)
        else:
            self._padded_like = self._build_padded_likelihood(self.likelihood, self._pad, self._stride)
        self.obstacle_count = sum(1 for c in raw_cells if c > 49)
        self.indoor_anchors: list[tuple[float, float]] = [
            (float(a[0]), float(a[1]))
            for a in (indoor_anchors or ())
            if isinstance(a, (list, tuple)) and len(a) >= 2 and _finite(a[0]) and _finite(a[1])
        ]

    def _build_padded_likelihood(self, like: Sequence[float], pad: int, stride: int) -> list[float]:
        w, h = self.width, self.height
        padded = [0.0] * ((h + 2 * pad) * stride)
        for gy in range(h):
            row_dst = (gy + pad) * stride + pad
            row_src = gy * w
            padded[row_dst : row_dst + w] = like[row_src : row_src + w]
        return padded

    def _build_likelihood_field(self, cells: Sequence[int], rad: int, sigma_m: float) -> list[float]:
        w, h, res = self.width, self.height, self.res
        out = [0.0] * (w * h)
        inv_2sig2 = 1.0 / max(1e-5, 2.0 * sigma_m * sigma_m)
        offsets: list[tuple[int, int, float]] = []
        for dy in range(-rad, rad + 1):
            for dx in range(-rad, rad + 1):
                d2 = (dx * dx + dy * dy) * (res * res)
                weight = math.exp(-d2 * inv_2sig2)
                if weight >= 0.05:
                    offsets.append((dx, dy, weight))
        for idx, val in enumerate(cells):
            if val <= 49:
                continue
            gx = idx % w
            gy = idx // w
            for dx, dy, weight in offsets:
                nx, ny = gx + dx, gy + dy
                if 0 <= nx < w and 0 <= ny < h:
                    nidx = ny * w + nx
                    if weight > out[nidx]:
                        out[nidx] = weight
        return out

    def _score_pose(self, pts: Sequence[tuple[float, float]], mx: float, my: float, myaw: float) -> tuple[float, int]:
        c, s = math.cos(myaw), math.sin(myaw)
        w, h, res, ox, oy = self.width, self.height, self.res, self.ox, self.oy
        lk = self.likelihood
        total = 0.0
        inliers = 0
        for px, py in pts:
            wx = c * px - s * py + mx
            wy = s * px + c * py + my
            gx = int((wx - ox) / res)
            gy = int((wy - oy) / res)
            if 0 <= gx < w and 0 <= gy < h:
                v = lk[gy * w + gx]
                total += v
                if v >= 0.42:
                    inliers += 1
        return total / max(1, len(pts)), inliers

    def _pose_in_free_space(self, mx: float, my: float) -> bool:
        gx = int((mx - self.ox) / self.res)
        gy = int((my - self.oy) / self.res)
        if not (0 <= gx < self.width and 0 <= gy < self.height):
            return False
        return bool(self.free_mask[gy * self.width + gx])

    def match(
        self,
        points_base: Sequence[tuple[float, float]],
        *,
        centers_xy: Sequence[tuple[float, float]],
        search_radius_m: float = 1.8,
        yaw_center_rad: Optional[float] = None,
        yaw_half_window_rad: float = math.pi,
        min_inlier_ratio: float = 0.55,
        min_peak_ratio: float = 1.25,
    ) -> ScanMatchResult:
        t0 = time.perf_counter()
        obs = evaluate_scan_observability(points_base)
        if not obs.observable:
            cx, cy = centers_xy[0] if centers_xy else (0.0, 0.0)
            return ScanMatchResult(False, obs.reason, cx, cy, 0.0, 0.0, 0.0, 1.0, 99.9, math.pi, obs, round((time.perf_counter() - t0) * 1000.0, 3))
        if self.obstacle_count < 8 or not centers_xy:
            cx, cy = centers_xy[0] if centers_xy else (0.0, 0.0)
            return ScanMatchResult(False, "empty_prior_structure", cx, cy, 0.0, 0.0, 0.0, 1.0, 99.9, math.pi, obs, round((time.perf_counter() - t0) * 1000.0, 3))

        pts = list(points_base)
        if len(pts) > 64:
            pts = pts[:: max(1, len(pts) // 64)]
        # 1. Jetson Orin NX optimized integer-offset coarse search (within 0.60m Gaussian blur basin)
        coarse_xy_step = max(self.res * 2.5, min(0.48, max(0.22, search_radius_m / 4.2)))
        coarse_yaw_step = math.radians(10.0)
        if yaw_center_rad is None or yaw_half_window_rad >= math.pi - 1e-3:
            num_yaws = int(round(2.0 * math.pi / coarse_yaw_step))
            yaws = [-math.pi + i * (2.0 * math.pi / num_yaws) for i in range(num_yaws)]
        else:
            steps_y = max(1, int(math.ceil(yaw_half_window_rad / coarse_yaw_step)))
            yaws = [wrap_angle(yaw_center_rad + k * coarse_yaw_step) for k in range(-steps_y, steps_y + 1)]

        peaks = native_structural_match(
            self.likelihood, self.free_mask, self.width, self.height, self._pad,
            self.res, self.ox, self.oy, pts, centers_xy, yaws, search_radius_m, coarse_xy_step,
        )
        if peaks is None:
            peaks = self._python_peaks(pts, centers_xy, yaws, search_radius_m, coarse_xy_step)
        if peaks is None:
            cx, cy = centers_xy[0]
            return ScanMatchResult(False, "no_free_candidate_in_window", cx, cy, 0.0, 0.0, 0.0, 1.0, 99.9, math.pi, obs, round((time.perf_counter() - t0) * 1000.0, 3))

        best_x, best_y, best_yaw, second_score = peaks
        final_score, inliers = self._score_pose(pts, best_x, best_y, best_yaw)
        inlier_ratio = round(inliers / max(1, len(pts)), 4)
        peak_ratio = round(final_score / max(0.05, second_score), 4) if second_score > 0.0 else 9.99
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        if inlier_ratio < min_inlier_ratio:
            return ScanMatchResult(
                False, "low_scan_inlier_ratio", best_x, best_y, best_yaw,
                round(final_score, 4), inlier_ratio, peak_ratio, 99.9, math.pi, obs, elapsed_ms,
            )
        if peak_ratio < min_peak_ratio:
            return ScanMatchResult(
                False, "symmetric_heading_ambiguity", best_x, best_y, best_yaw,
                round(final_score, 4), inlier_ratio, peak_ratio, 99.9, math.pi, obs, elapsed_ms,
            )
        pos_std = round(max(0.03, 0.14 * (1.0 - 0.5 * min(1.0, inlier_ratio))), 4)
        yaw_std = round(math.radians(max(0.6, 3.2 * (1.0 - 0.55 * min(1.0, inlier_ratio)))), 5)
        return ScanMatchResult(
            True, "scan_map_matched", round(best_x, 4), round(best_y, 4), round(best_yaw, 5),
            round(final_score, 4), inlier_ratio, peak_ratio, pos_std, yaw_std, obs, elapsed_ms,
        )

    def _python_peaks(
        self, pts: Sequence[tuple[float, float]], centers_xy: Sequence[tuple[float, float]],
        yaws: Sequence[float], search_radius_m: float, coarse_xy_step: float,
    ) -> tuple[float, float, float, float] | None:
        coarse_pts = pts[:: max(1, len(pts) // 24)]
        if self._padded_like is None:
            self._padded_like = self._build_padded_likelihood(self.likelihood, self._pad, self._stride)
        w, h, res, ox, oy = self.width, self.height, self.res, self.ox, self.oy
        inv_res = 1.0 / res
        plike = self._padded_like
        pad = self._pad
        stride = self._stride
        inv_n_coarse = 1.0 / max(1, len(coarse_pts))
        inv_n_pts = 1.0 / max(1, len(pts))

        xy_grid_candidates: list[tuple[int, float, float]] = []
        seen_cells: set[tuple[int, int]] = set()
        rad_steps = max(0, int(math.ceil(search_radius_m / coarse_xy_step)))
        for cx, cy in centers_xy:
            for ix in range(-rad_steps, rad_steps + 1):
                for iy in range(-rad_steps, rad_steps + 1):
                    if math.hypot(ix * coarse_xy_step, iy * coarse_xy_step) > search_radius_m + 1e-6:
                        continue
                    mx = cx + ix * coarse_xy_step
                    my = cy + iy * coarse_xy_step
                    key = (int(round(mx / coarse_xy_step)), int(round(my / coarse_xy_step)))
                    if key in seen_cells or not self._pose_in_free_space(mx, my):
                        continue
                    seen_cells.add(key)
                    cgx = int((mx - ox) * inv_res)
                    cgy = int((my - oy) * inv_res)
                    xy_grid_candidates.append(((cgy + pad) * stride + (cgx + pad), mx, my))

        if not xy_grid_candidates:
            return None

        yaw_best: list[tuple[float, float, float, float]] = []
        for yw in yaws:
            c, s = math.cos(yw), math.sin(yw)
            flat_offs: list[int] = []
            for px, py in coarse_pts:
                dgx = int(round((c * px - s * py) * inv_res))
                dgy = int(round((s * px + c * py) * inv_res))
                if -pad <= dgx <= pad and -pad <= dgy <= pad:
                    flat_offs.append(dgy * stride + dgx)
            best_tot = -1.0
            best_mx = best_my = 0.0
            for base_idx, mx, my in xy_grid_candidates:
                total = 0.0
                for off in flat_offs:
                    total += plike[base_idx + off]
                if total > best_tot:
                    best_tot = total
                    best_mx = mx
                    best_my = my
            yaw_best.append((best_tot * inv_n_coarse, best_mx, best_my, yw))

        yaw_best.sort(key=lambda item: item[0], reverse=True)

        def _refine_peak(init_x: float, init_y: float, init_yaw: float, stages: tuple[tuple[float, float], ...]) -> tuple[float, float, float, float]:
            bx, by, byaw = init_x, init_y, init_yaw
            bsc, _ = self._score_pose(pts, bx, by, byaw)
            for xy_s, y_s in stages:
                for _ in range(3):
                    improved = False
                    c_cur, s_cur = math.cos(byaw), math.sin(byaw)
                    rot_pts = [((c_cur * px - s_cur * py - ox) * inv_res, (s_cur * px + c_cur * py - oy) * inv_res) for px, py in pts]
                    for dx, dy in ((-xy_s, 0.0), (xy_s, 0.0), (0.0, -xy_s), (0.0, xy_s), (-xy_s, -xy_s), (xy_s, xy_s), (-xy_s, xy_s), (xy_s, -xy_s)):
                        nx, ny = bx + dx, by + dy
                        if not self._pose_in_free_space(nx, ny):
                            continue
                        sx, sy = nx * inv_res, ny * inv_res
                        tot = 0.0
                        for rx, ry in rot_pts:
                            gx = int(rx + sx)
                            gy = int(ry + sy)
                            if 0 <= gx < w and 0 <= gy < h:
                                tot += self.likelihood[gy * w + gx]
                        sc = tot * inv_n_pts
                        if sc > bsc + 1e-5:
                            bsc, bx, by = sc, nx, ny
                            improved = True
                    for dyaw in (-y_s, y_s, -2.0 * y_s, 2.0 * y_s):
                        nyaw = wrap_angle(byaw + dyaw)
                        sc, _ = self._score_pose(pts, bx, by, nyaw)
                        if sc > bsc + 1e-5:
                            bsc, byaw = sc, nyaw
                            improved = True
                    if not improved:
                        break
            return bsc, bx, by, byaw

        top_score, best_x, best_y, best_yaw = _refine_peak(
            yaw_best[0][1],
            yaw_best[0][2],
            yaw_best[0][3],
            ((0.18, math.radians(3.2)), (0.06, math.radians(1.1)), (0.025, math.radians(0.35))),
        )

        # Distinct second-mode check (> 24 deg or > 0.9 m away) refined symmetrically to reject 180-deg corridor ambiguity
        second_score = 0.0
        for _, mx2, my2, yw2 in yaw_best[1:]:
            if abs(wrap_angle(yw2 - best_yaw)) >= math.radians(24.0) or math.hypot(mx2 - best_x, my2 - best_y) >= 0.90:
                second_score, _, _, _ = _refine_peak(
                    mx2, my2, yw2,
                    ((0.16, math.radians(3.0)), (0.05, math.radians(0.9))),
                )
                break

        return best_x, best_y, best_yaw, second_score


class EpochContinuousOdomFuser:
    """Seamlessly fuse FAST-LIVO2 odometry with wheel-IMU fallback without coordinate epoch jumps."""

    def __init__(self, *, max_livo_step_jump_m: float = .35, max_livo_yaw_jump_rad: float = .38,
                 livo_timeout_s: float = .55) -> None:
        self.max_livo_step_jump_m = max_livo_step_jump_m
        self.max_livo_yaw_jump_rad = max_livo_yaw_jump_rad
        self.livo_timeout_s = livo_timeout_s
        self.pose = dict(x=0., y=0., yaw=0.)
        self.initialized = self.livo_healthy = self.livo_degraded = False
        self.degeneration_events = self._recovery_streak = 0
        self.active_source = "uninitialized"
        self.continuity_fault = None
        self._wheel = deque(maxlen=512)
        self._previous_lio = None
        self._anchor = None
        self.pose_time = None

    @staticmethod
    def _delta(a,b):
        dx,dy=b[0]-a[0],b[1]-a[1]
        c,s=math.cos(a[2]),math.sin(a[2])
        return c*dx+s*dy,-s*dx+c*dy,wrap_angle(b[2]-a[2])

    @staticmethod
    def _apply(a,d):
        c,s=math.cos(a[2]),math.sin(a[2])
        return (a[0]+c*d[0]-s*d[1],a[1]+s*d[0]+c*d[1],wrap_angle(a[2]+d[2]))

    def _wheel_at(self, t):
        for i in range(len(self._wheel)-1,-1,-1):
            stamp,pose = self._wheel[i]
            if stamp == t:
                return pose
            if stamp<t:
                if i+1==len(self._wheel):
                    return None
                end,next_pose=self._wheel[i+1]
                if end-stamp > .35:
                    return None
                r=(t-stamp)/(end-stamp)
                return (pose[0]+r*(next_pose[0]-pose[0]), pose[1]+r*(next_pose[1]-pose[1]),
                        wrap_angle(pose[2]+r*wrap_angle(next_pose[2]-pose[2])))
        return None

    def _publish(self, t, pose):
        self.pose_time=t
        self.pose=dict(x=pose[0],y=pose[1],yaw=pose[2])
        self.initialized=True
        return dict(self.pose)

    def _project(self,t):
        stamp,pose=self._anchor
        if stamp==t:
            return pose
        start,end=self._wheel_at(stamp),self._wheel_at(t)
        if start is None or end is None:
            return None
        return self._apply(pose,self._delta(start,end))

    def _blocked(self,reason):
        self.continuity_fault=reason
        self.active_source="continuity_unavailable"
        return dict(self.pose)

    def ingest_wheel_imu(self,x,y,yaw,*,mono_s):
        if self.continuity_fault or not all(map(_finite,(x,y,yaw,mono_s))):
            return dict(self.pose)
        t=mono_s
        wheel=(x,y,wrap_angle(yaw))
        if self._wheel and t<=self._wheel[-1][0]:
            return dict(self.pose)
        prior=self._wheel[-1][0] if self._wheel else None
        self._wheel.append((t,wheel))
        if self._previous_lio is None:
            self.active_source="wheel_imu_local"
            self._anchor=(t,wheel)
            return self._publish(t,wheel)
        if t<self._anchor[0]:
            return dict(self.pose)
        if prior is not None and t-prior>.35 and self._anchor[0]<t and self._anchor[0]<t-.35:
            return self._blocked("unwitnessed_wheel_interval")
        projected=self._project(t)
        if projected is None:
            # Without an overlapping wheel measurement keep the last dated LIO.
            if t-self._previous_lio[0]>self.livo_timeout_s:
                return self._blocked("unpaired_lio_wheel_handover")
            return dict(self.pose)
        if t-self._previous_lio[0]>self.livo_timeout_s or self.livo_degraded:
            if not self.livo_degraded:
                self.degeneration_events+=1
                self.livo_degraded=True
                self.livo_healthy=False
                self._recovery_streak=0
            self.active_source="wheel_imu_bridge"
            self._anchor=(t,projected)
        return self._publish(t,projected)

    def ingest_livo(self,x,y,yaw,*,mono_s,pos_std_m=.02):
        if self.continuity_fault:
            return dict(self.pose)
        if not all(map(_finite,(x,y,yaw,mono_s,pos_std_m))) or pos_std_m>.60:
            if self.livo_healthy:
                self.degeneration_events+=1
            self.livo_healthy=False
            self.livo_degraded=True
            self._recovery_streak=0
            return dict(self.pose)
        t=mono_s
        raw=(x,y,wrap_angle(yaw))
        previous=self._previous_lio
        if previous and t<=previous[0]:
            return dict(self.pose)
        self._previous_lio=(t,raw)
        if previous is None:
            corrected=self._wheel_at(t) if self.initialized else raw
            if corrected is None:
                self._previous_lio=None
                return dict(self.pose)
        else:
            delta=self._delta(previous[1],raw)
            wheel0,wheel1=self._wheel_at(previous[0]),self._wheel_at(t)
            if t-previous[0]>self.livo_timeout_s and (wheel0 is None or wheel1 is None):
                if self.livo_degraded and self.active_source=="wheel_imu_bridge" and wheel1 is not None:
                    # Continuous wheel odometry has already carried the published epoch.
                    # The next LIO deltas can be checked against new overlapping samples.
                    self._recovery_streak=0
                    return dict(self.pose)
                return self._blocked("unwitnessed_lio_interval")
            if wheel0 is not None and wheel1 is not None:
                ref=self._delta(wheel0,wheel1)
                dubious=(math.hypot(delta[0]-ref[0],delta[1]-ref[1])>
                         max(self.max_livo_step_jump_m,.55*math.hypot(*ref[:2])) or
                         abs(wrap_angle(delta[2]-ref[2]))>self.max_livo_yaw_jump_rad)
            else:
                dt=t-previous[0]
                dubious=(math.hypot(*delta[:2])>max(self.max_livo_step_jump_m,2.2*dt) or
                         abs(delta[2])>max(self.max_livo_yaw_jump_rad,2.8*dt))
            if dubious:
                if not self.livo_degraded:
                    self.degeneration_events+=1
                self.livo_healthy=False
                self.livo_degraded=True
                self._recovery_streak=0
                if wheel1 is None:
                    return self._blocked("unwitnessed_lio_discontinuity")
                self.active_source="wheel_imu_bridge"
                return dict(self.pose)
            if self.livo_degraded:
                self._recovery_streak+=1
                if self._recovery_streak<3:
                    return dict(self.pose)
                corrected=self._project(t)
                if corrected is None:
                    return dict(self.pose)
            else:
                corrected=self._apply(self._anchor[1],delta)
        self._anchor=(t,corrected)
        self.livo_healthy=True
        self.livo_degraded=False
        self.active_source="fast_livo2"
        end=self._wheel[-1][0] if self._wheel and self._wheel[-1][0]>t else t
        projected=self._project(end)
        return self._publish(end,projected) if projected is not None else self._publish(t,corrected)


def save_warm_pose_cache(
    path: str | Path,
    *,
    map_x: float,
    map_y: float,
    map_yaw: float,
    origin_lla: Sequence[float],
    map_id: Optional[str] = None,
    stamp_unix: Optional[float] = None,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": 1,
        "saved_at_unix": round(float(time.time() if stamp_unix is None else stamp_unix), 3),
        "map_id": map_id,
        "origin_lla": [round(float(v), 7) for v in origin_lla[:3]],
        "map_pose": {"x": round(float(map_x), 4), "y": round(float(map_y), 4), "yaw": round(wrap_angle(float(map_yaw)), 5)},
    }
    raw = (json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".warm-pose-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def load_warm_pose_cache(path: str | Path, *, max_age_s: float = 86400.0 * 7) -> Optional[dict[str, Any]]:
    target = Path(path)
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_bytes().decode("utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            return None
        saved_at = float(data["saved_at_unix"])
        if time.time() - saved_at > max_age_s:
            return None
        mp = data["map_pose"]
        if not all(_finite(mp.get(k)) for k in ("x", "y", "yaw")):
            return None
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _blend_at_observation(current, target, anchor_xy, **limits):
    """Bound the actual observation's shift, even far from the odometry origin."""
    def at_anchor(transform):
        return SE2Transform(*transform.apply_point(anchor_xy), transform.yaw)

    correction = blend_se2(at_anchor(current), at_anchor(target), **limits)
    dx, dy = SE2Transform(yaw=correction.yaw).apply_point(anchor_xy)
    return SE2Transform(correction.tx - dx, correction.ty - dy, correction.yaw)


def _cap_variances(cov, limits):
    """Apply diagonal caps as D P D, preserving positive semidefiniteness."""
    scale = [math.sqrt(limit / cov[i][i]) if cov[i][i] > limit else 1.0
             for i, limit in enumerate(limits)]
    return [[cov[i][j] * (scale[i] * scale[j]) for j in range(3)] for i in range(3)]


class GnssSlamFusionEngine:
    """All-condition FAST-LIVO2 + GNSS 5-mode relocalizer & covariance-weighted SE(2) EKF."""

    def __init__(
        self,
        origin_lla: Optional[Iterable[float]],
        *,
        lever_arm_xy: Optional[tuple[float, float]] = (-0.08, 0.0),
        min_span_m: float = 0.85,
        max_rms_m: float = 0.24,
        initial_transform: Optional[SE2Transform] = None,
        structural_matcher: Optional[StructuralScanMatcher] = None,
        warm_pose: Optional[dict[str, Any]] = None,
        mahalanobis_gate_chi2: float = 16.0,
    ) -> None:
        self.origin_lla = tuple(float(v) for v in origin_lla) if origin_lla is not None else None
        self.lever_arm_xy = tuple(float(v) for v in lever_arm_xy) if lever_arm_xy is not None else None
        self.min_span_m = float(min_span_m)
        self.max_rms_m = float(max_rms_m)
        self.structural_matcher = structural_matcher
        self.warm_pose = warm_pose if (warm_pose and self.origin_lla is not None and
                tuple(warm_pose.get("origin_lla") or ())==self.origin_lla) else None
        self.mahalanobis_gate_chi2 = float(mahalanobis_gate_chi2)

        self.t_map_odom = initial_transform or SE2Transform()
        self._ekf_tf = self.t_map_odom
        self.aligned = initial_transform is not None
        self.mode = "PRIOR_ALIGNED" if self.aligned else "UNALIGNED"
        self.reloc_method = "prior_transform" if self.aligned else "pending"
        self.observability = "unknown"

        # 3x3 diagonal/full covariance on [tx, ty, yaw]
        self._cov: list[list[float]] = (
            [[0.0025, 0.0, 0.0], [0.0, 0.0025, 0.0], [0.0, 0.0, 0.0004]]
            if self.aligned
            else [[25.0, 0.0, 0.0], [0.0, 25.0, 0.0], [0.0, 0.0, math.pi * math.pi]]
        )
        # Samples: (ant_ox, ant_oy, odom_yaw, east, north, sigma_m)
        self.samples: list[tuple[float, float, float, float, float, float]] = []
        self._stationary_enu_cluster: deque[tuple[float, float, float]] = deque(maxlen=12)
        self._prev_odom_for_predict: Optional[tuple[float, float, float]] = None
        self._chord_anchor: Optional[tuple[float, float, float, float, float]] = None

        self.last_rms_m: Optional[float] = 0.0 if self.aligned else None
        self.last_fix: Optional[RtkGgaObservation] = None
        self.last_enu: Optional[list[float]] = None
        self.updates_applied = 0
        self.outliers_rejected = 0
        self.indoor_refinements = 0
        self.slam_degraded = False
        self.bootstrap_recommended = False
        self.aligned_at_mono: Optional[float] = time.monotonic() if self.aligned else None
        self._started_mono = time.monotonic()
        self._state_lock = threading.RLock()

    @property
    def pos_std_m(self) -> float:
        return round(math.sqrt(max(1e-6, 0.5 * (self._cov[0][0] + self._cov[1][1]))), 4)

    @property
    def yaw_std_deg(self) -> float:
        return round(math.degrees(math.sqrt(max(1e-8, self._cov[2][2]))), 3)

    def set_lever_arm(self, lx: float, ly: float) -> None:
        if _finite(lx) and _finite(ly) and math.hypot(lx, ly) <= 3.0:
            self.lever_arm_xy = (float(lx), float(ly))

    def set_structural_matcher(self, matcher: Optional[StructuralScanMatcher]) -> None:
        self.structural_matcher = matcher

    def _antenna_in_odom(self, odom_x: float, odom_y: float, odom_yaw: float) -> tuple[float, float]:
        lx, ly = self.lever_arm_xy
        c, s = math.cos(odom_yaw), math.sin(odom_yaw)
        return odom_x + c * lx - s * ly, odom_y + s * lx + c * ly

    def _solve_from_known_map_pose(
        self,
        map_x: float,
        map_y: float,
        map_yaw: float,
        *,
        odom_x: float,
        odom_y: float,
        odom_yaw: float,
        pos_std_m: float,
        yaw_std_rad: float,
        mode: str,
        method: str,
    ) -> SE2Transform:
        tf_yaw = wrap_angle(map_yaw - odom_yaw)
        c, s = math.cos(tf_yaw), math.sin(tf_yaw)
        tx = map_x - (c * odom_x - s * odom_y)
        ty = map_y - (s * odom_x + c * odom_y)
        self.t_map_odom = SE2Transform(tx, ty, tf_yaw)
        self._ekf_tf = self.t_map_odom
        p_var = max(1e-4, pos_std_m * pos_std_m)
        y_var = max(1e-6, yaw_std_rad * yaw_std_rad)
        self._cov = [[p_var, 0.0, 0.0], [0.0, p_var, 0.0], [0.0, 0.0, y_var]]
        self.aligned = True
        self.mode = mode
        self.reloc_method = method
        self.bootstrap_recommended = False
        self.last_rms_m = round(pos_std_m, 4)
        self.updates_applied += 1
        if self.aligned_at_mono is None:
            self.aligned_at_mono = time.monotonic()
        return self.t_map_odom

    def step_odometry(
        self,
        odom_x: float,
        odom_y: float,
        odom_yaw: float,
        *,
        slam_degraded: bool = False,
    ) -> None:
        with self._state_lock:
            if not all(map(_finite, (odom_x, odom_y, odom_yaw))):
                return
            self.slam_degraded = bool(slam_degraded)
            if self._prev_odom_for_predict is None:
                self._prev_odom_for_predict = (odom_x, odom_y, odom_yaw)
                return
            px, py, pyaw = self._prev_odom_for_predict
            ds = math.hypot(odom_x - px, odom_y - py)
            dyaw = abs(wrap_angle(odom_yaw - pyaw))
            self._prev_odom_for_predict = (odom_x, odom_y, odom_yaw)
            if not self.aligned or (ds < 1e-4 and dyaw < 1e-5):
                return
            # EKF covariance prediction: boost process noise 4x if FAST-LIVO2 is degraded in open field!
            deg_mult = 4.5 if slam_degraded else 1.0
            q_pos = (0.018 * ds + 0.002) ** 2 * deg_mult
            q_yaw = (0.012 * ds + 0.025 * dyaw + 0.0008) ** 2 * deg_mult
            self._cov[0][0] = min(9.0, self._cov[0][0] + q_pos)
            self._cov[1][1] = min(9.0, self._cov[1][1] + q_pos)
            self._cov[2][2] = min(1.0, self._cov[2][2] + q_yaw)

    def _check_scan_seed(self, result: ScanMatchResult) -> ScanMatchResult:
        """Recheck the antenna position at admission, including fixes received during matching."""
        fix = self.last_fix
        if not result.admitted or fix is None or not fix.admitted_coarse:
            return result
        if self.lever_arm_xy is None or self.last_enu is None:
            return replace(result, admitted=False, reason="missing_antenna_calibration")
        ex, ey = self._antenna_in_odom(result.map_x, result.map_y, result.map_yaw)
        error = math.hypot(ex - self.last_enu[0], ey - self.last_enu[1])
        limit = max(0.35, 3.0 * math.hypot(fix.pos_std_m, result.pos_std_m))
        if not math.isfinite(error) or error > limit:
            self.bootstrap_recommended = True
            return replace(result, admitted=False, reason="scan_gnss_disagreement")
        return result

    def try_scan_relocalization_or_refine(
        self,
        scan_points_base: Sequence[tuple[float, float]],
        *,
        odom_x: float,
        odom_y: float,
        odom_yaw: float,
    ) -> Optional[ScanMatchResult]:
        """Attempt 0-motion relocalization (GPS-seeded outdoor OR NO_FIX indoor) or indoor drift refinement."""
        obs = evaluate_scan_observability(scan_points_base)
        with self._state_lock:
            self.observability = obs.reason
            matcher = self.structural_matcher
            is_aligned = self.aligned
            cur_mode = self.mode
            cur_tf = self.t_map_odom
            warm_pose = self.warm_pose
            last_fix = self.last_fix
            last_enu = list(self.last_enu) if self.last_enu is not None else None
            if matcher is None:
                if not is_aligned and last_fix and last_fix.admitted_coarse:
                    self.bootstrap_recommended = True
                return None

        # Case A: Already aligned & indoors (NO_FIX) -> lightweight local drift clamping against FAST-LIVO2 map!
        if is_aligned:
            if cur_mode == "INDOOR_ODOM_HOLD" and obs.observable:
                pred = cur_tf.apply_pose({"x": odom_x, "y": odom_y, "yaw": odom_yaw})
                res = matcher.match(
                    scan_points_base,
                    centers_xy=[(pred["x"], pred["y"])],
                    search_radius_m=0.45,
                    yaw_center_rad=pred["yaw"],
                    yaw_half_window_rad=math.radians(9.0),
                    min_inlier_ratio=0.62,
                    min_peak_ratio=1.12,
                )
                if res.admitted:
                    tf_yaw = wrap_angle(res.map_yaw - odom_yaw)
                    c, s = math.cos(tf_yaw), math.sin(tf_yaw)
                    target = SE2Transform(
                        res.map_x - (c * odom_x - s * odom_y),
                        res.map_y - (s * odom_x + c * odom_y),
                        tf_yaw,
                    )
                    with self._state_lock:
                        if self.mode == "INDOOR_ODOM_HOLD":
                            self._ekf_tf = _blend_at_observation(
                                self._ekf_tf, target, (odom_x, odom_y),
                                alpha_pos=0.22, alpha_yaw=0.18, max_step_m=0.04, max_step_rad=0.012,
                            )
                            self.t_map_odom = self._ekf_tf
                            self._cov = _cap_variances(
                                self._cov, (res.pos_std_m ** 2, res.pos_std_m ** 2, res.yaw_std_rad ** 2)
                            )
                            self.indoor_refinements += 1
                return res
            return None

        # Case B: Unaligned + Warm start cache available (indoor or outdoor)
        if isinstance(warm_pose, dict) and obs.observable:
            wp = warm_pose["map_pose"]
            res = matcher.match(
                scan_points_base,
                centers_xy=[(float(wp["x"]), float(wp["y"]))],
                search_radius_m=0.65,
                yaw_center_rad=float(wp["yaw"]),
                yaw_half_window_rad=math.radians(18.0),
                min_inlier_ratio=0.58,
                min_peak_ratio=1.20,
            )
            if res.admitted:
                with self._state_lock:
                    res = self._check_scan_seed(res)
                    if not self.aligned and res.admitted:
                        self._solve_from_known_map_pose(
                            res.map_x, res.map_y, res.map_yaw,
                            odom_x=odom_x, odom_y=odom_y, odom_yaw=odom_yaw,
                            pos_std_m=res.pos_std_m, yaw_std_rad=res.yaw_std_rad,
                            mode="RTK_FIXED" if (self.last_fix and self.last_fix.admitted_tight) else "INDOOR_ODOM_HOLD",
                            method="WARM_START_SCAN_VERIFIED",
                        )
                return res

        # Case C: Unaligned + GPS coarse/tight seed available -> Mode 3 GNSS_SEEDED_LIVO_SCAN_LOCK!
        if last_enu is not None and last_fix is not None and last_fix.admitted_coarse:
            if not obs.observable:
                with self._state_lock:
                    if not self.aligned:
                        self.bootstrap_recommended = True
                return ScanMatchResult(False, obs.reason, last_enu[0], last_enu[1], 0.0, 0.0, 0.0, 1.0, 99.9, math.pi, obs)
            rad_m = max(1.0, min(3.5, 2.5 * last_fix.pos_std_m + 0.35))
            res = matcher.match(
                scan_points_base,
                centers_xy=[(last_enu[0], last_enu[1])],
                search_radius_m=rad_m,
                min_inlier_ratio=0.55,
                min_peak_ratio=1.28,
            )
            with self._state_lock:
                res = self._check_scan_seed(res)
                if not self.aligned:
                    if res.admitted:
                        self._solve_from_known_map_pose(
                            res.map_x, res.map_y, res.map_yaw,
                            odom_x=odom_x, odom_y=odom_y, odom_yaw=odom_yaw,
                            pos_std_m=min(res.pos_std_m, last_fix.pos_std_m),
                            yaw_std_rad=res.yaw_std_rad,
                            mode="RTK_FIXED" if last_fix.admitted_tight else "GNSS_FUSED",
                            method="GNSS_SEEDED_LIVO_SCAN_LOCK",
                        )
                    else:
                        self.bootstrap_recommended = True
            return res

        # Case D: Unaligned + NO GPS (Indoors!) -> Mode 5 INDOOR_LIVO_MAP_LOCK over indoor structural anchors!
        anchors = matcher.indoor_anchors
        if anchors and obs.observable:
            res = matcher.match(
                scan_points_base,
                centers_xy=anchors,
                search_radius_m=3.2,
                min_inlier_ratio=0.58,
                min_peak_ratio=1.30,
            )
            if res.admitted:
                with self._state_lock:
                    res = self._check_scan_seed(res)
                    if not self.aligned and res.admitted:
                        self._solve_from_known_map_pose(
                            res.map_x, res.map_y, res.map_yaw,
                            odom_x=odom_x, odom_y=odom_y, odom_yaw=odom_yaw,
                            pos_std_m=res.pos_std_m, yaw_std_rad=res.yaw_std_rad,
                            mode="INDOOR_ODOM_HOLD",
                            method="INDOOR_LIVO_MAP_LOCK",
                        )
            return res
        return None

    def observe_rtk(
        self,
        obs: RtkGgaObservation,
        *,
        odom_x: float,
        odom_y: float,
        odom_yaw: float,
        slam_degraded: bool = False,
        odometry_already_predicted: bool = False,
    ) -> SE2Transform:
        with self._state_lock:
            return self._observe_rtk_locked(
                obs,
                odom_x=odom_x,
                odom_y=odom_y,
                odom_yaw=odom_yaw,
                slam_degraded=slam_degraded,
                odometry_already_predicted=odometry_already_predicted,
            )

    def _observe_rtk_locked(
        self,
        obs: RtkGgaObservation,
        *,
        odom_x: float,
        odom_y: float,
        odom_yaw: float,
        slam_degraded: bool = False,
        odometry_already_predicted: bool = False,
    ) -> SE2Transform:
        if (not all(map(_finite, (odom_x, odom_y, odom_yaw))) or
                obs.admitted_coarse and (
                    not all(map(_finite, (obs.latitude, obs.longitude, obs.altitude, obs.pos_std_m))) or
                    (obs.heading_rad is not None and not _finite(obs.heading_rad)) or
                    (obs.heading_std_rad is not None and not _finite(obs.heading_std_rad)))):
            self.outliers_rejected += 1
            return self.t_map_odom
        if not odometry_already_predicted:
            self.step_odometry(odom_x, odom_y, odom_yaw, slam_degraded=slam_degraded)
        self.last_fix = obs

        if not obs.admitted_coarse:
            if self.aligned:
                self.mode = "RTK_FLOAT_HOLD" if obs.fix_quality == 5 else "INDOOR_ODOM_HOLD"
            return self.t_map_odom

        if self.origin_lla is None:
            self.origin_lla = (obs.latitude, obs.longitude, obs.altitude)
        east, north, _ = lla_to_enu(obs.latitude, obs.longitude, obs.altitude, self.origin_lla)
        self.last_enu = [round(east, 4), round(north, 4)]
        if self.lever_arm_xy is None:
            return self.t_map_odom
        sigma_m = max(0.02, float(obs.pos_std_m))
        ax, ay = self._antenna_in_odom(odom_x, odom_y, odom_yaw)

        # Mode 1: Dual-antenna / VTG heading available -> Instant 0-motion lock!
        if not self.aligned and obs.heading_rad is not None and (obs.admitted_tight or obs.fix_quality in (2, 4, 5)):
            lx, ly = self.lever_arm_xy
            ch, sh = math.cos(obs.heading_rad), math.sin(obs.heading_rad)
            base_e = east - (ch * lx - sh * ly)
            base_n = north - (sh * lx + ch * ly)
            return self._solve_from_known_map_pose(
                base_e, base_n, obs.heading_rad,
                odom_x=odom_x, odom_y=odom_y, odom_yaw=odom_yaw,
                pos_std_m=sigma_m,
                yaw_std_rad=obs.heading_std_rad or math.radians(1.2),
                mode="RTK_FIXED" if obs.admitted_tight else "GNSS_FUSED",
                method="GNSS_DUAL_HEADING_INSTANT",
            )

        # A single antenna cannot validate cached heading after a restart. Independent
        # scan matching can use the cache as a search seed; otherwise measure a baseline.

        # Unaligned trajectory accumulation for Mode 4 (GNSS_ACTIVE_SHORT_BASELINE)
        if not self.aligned:
            if obs.fix_quality in (1, 2, 4, 5):
                if not self.samples:
                    self._stationary_enu_cluster.append((east, north, sigma_m))
                    w_sum = sum(1.0 / (s * s) for _, _, s in self._stationary_enu_cluster)
                    avg_e = sum(e / (s * s) for e, _, s in self._stationary_enu_cluster) / w_sum
                    avg_n = sum(n / (s * s) for _, n, s in self._stationary_enu_cluster) / w_sum
                    avg_s = math.sqrt(1.0 / w_sum)
                    self.samples = [(ax, ay, odom_yaw, avg_e, avg_n, avg_s)]
                elif len(self.samples) == 1 and math.hypot(ax - self.samples[0][0], ay - self.samples[0][1]) < 0.08:
                    self._stationary_enu_cluster.append((east, north, sigma_m))
                    w_sum = sum(1.0 / (s * s) for _, _, s in self._stationary_enu_cluster)
                    avg_e = sum(e / (s * s) for e, _, s in self._stationary_enu_cluster) / w_sum
                    avg_n = sum(n / (s * s) for _, n, s in self._stationary_enu_cluster) / w_sum
                    avg_s = math.sqrt(1.0 / w_sum)
                    # Keep initial stationary odom anchor fixed so slow acceleration never drags samples[0] forward!
                    self.samples[0] = (self.samples[0][0], self.samples[0][1], self.samples[0][2], avg_e, avg_n, avg_s)
                elif math.hypot(ax - self.samples[-1][0], ay - self.samples[-1][1]) >= 0.12:
                    self.samples.append((ax, ay, odom_yaw, east, north, sigma_m))
                    if len(self.samples) > 64:
                        self.samples.pop(0)

                req_span = self.min_span_m if obs.fix_quality == 4 else max(1.25, self.min_span_m * 1.45)
                if obs.fix_quality == 1 or obs.quality_label.startswith("NAVSAT_"):
                    req_span=max(req_span,8.*sigma_m)
                solved = self._solve_weighted_procrustes(min_span_m=req_span)
                if solved is None and len(self.samples) >= 3:
                    # The last few centimetres before stopping may cross the span
                    # threshold without filling another sampling interval. Fit
                    # the measured endpoint in place of the last retained point.
                    start, previous, last = self.samples[0], self.samples[-2], self.samples[-1]
                    terminal = (ax, ay, odom_yaw, east, north, sigma_m)
                    if (0.0 < math.dist(terminal[:2], last[:2]) < 0.12
                            and math.dist(terminal[:2], previous[:2]) >= 0.12
                            and math.dist(terminal[:2], start[:2]) > math.dist(last[:2], start[:2])
                            and min(math.dist(last[:2], start[:2]), math.dist(last[3:5], start[3:5])) < req_span
                            and min(math.dist(terminal[:2], start[:2]),
                                    math.dist(terminal[3:5], start[3:5])) >= req_span):
                        solved = self._solve_weighted_procrustes(min_span_m=req_span, terminal=terminal)
                if solved is not None:
                    tf, rms, yaw_std = solved
                    self.t_map_odom = tf
                    self._ekf_tf = tf
                    self.last_rms_m = rms
                    p_var = max(0.0009, rms * rms)
                    self._cov = [[p_var, 0.0, 0.0], [0.0, p_var, 0.0], [0.0, 0.0, yaw_std * yaw_std]]
                    self.aligned = True
                    self.mode = "RTK_FIXED" if obs.admitted_tight else "GNSS_FUSED"
                    self.reloc_method = "GNSS_ACTIVE_SHORT_BASELINE"
                    self.bootstrap_recommended = False
                    self.updates_applied += 1
                    self._chord_anchor = (ax, ay, east, north, sigma_m)
                    if self.aligned_at_mono is None:
                        self.aligned_at_mono = time.monotonic()
                    return self.t_map_odom
            self.mode = "RTK_ALIGNING_YAW"
            self.bootstrap_recommended = True
            return self.t_map_odom

        # Aligned continuous SE(2) EKF update!
        # In aligned mode: fuse RTK_FIXED always; fuse RTK_FLOAT/DGPS when SLAM is degraded or pos_std exceeds GPS std!
        allow_float_fusion = (
            obs.fix_quality in (1, 2, 5)
            and (self.slam_degraded or self.pos_std_m >= (sigma_m if obs.fix_quality==1 else 0.18))
        )
        if not obs.admitted_tight and not allow_float_fusion:
            self.mode = "RTK_FLOAT_HOLD" if obs.fix_quality == 5 else "INDOOR_ODOM_HOLD"
            return self.t_map_odom

        return self._ekf_update_gnss(
            east=east,
            north=north,
            sigma_m=sigma_m,
            ax=ax,
            ay=ay,
            is_tight=obs.admitted_tight,
        )

    def _ekf_update_gnss(
        self,
        *,
        east: float,
        north: float,
        sigma_m: float,
        ax: float,
        ay: float,
        is_tight: bool,
    ) -> SE2Transform:
        tx, ty, yaw = self._ekf_tf.tx, self._ekf_tf.ty, self._ekf_tf.yaw
        c, s = math.cos(yaw), math.sin(yaw)
        pred_e = c * ax - s * ay + tx
        pred_n = s * ax + c * ay + ty
        rx = east - pred_e
        ry = north - pred_n

        # H = [[1, 0, -s*ax - c*ay], [0, 1, c*ax - s*ay]]
        h02 = -s * ax - c * ay
        h12 = c * ax - s * ay
        P = self._cov
        r_var = sigma_m * sigma_m

        # S = H P H^T + R (2x2 symmetric)
        s00 = P[0][0] + 2.0 * h02 * P[0][2] + h02 * h02 * P[2][2] + r_var
        s01 = P[0][1] + h12 * P[0][2] + h02 * P[1][2] + h02 * h12 * P[2][2]
        s11 = P[1][1] + 2.0 * h12 * P[1][2] + h12 * h12 * P[2][2] + r_var
        det_s = s00 * s11 - s01 * s01
        if not math.isfinite(det_s) or det_s <= 0.0 or s00 <= 0.0 or s11 <= 0.0:
            self.outliers_rejected += 1
            return self.t_map_odom
        inv_s00 = s11 / det_s
        inv_s01 = -s01 / det_s
        inv_s11 = s00 / det_s

        # Mahalanobis innovation gate against GPS multipath spikes!
        maha_d2 = rx * (inv_s00 * rx + inv_s01 * ry) + ry * (inv_s01 * rx + inv_s11 * ry)
        if (not math.isfinite(maha_d2) or
                (maha_d2 > self.mahalanobis_gate_chi2 and math.hypot(rx, ry) > max(0.35, 3.0 * sigma_m))):
            self.outliers_rejected += 1
            return self.t_map_odom

        # PH^T (3x2)
        pht00 = P[0][0] + h02 * P[0][2]
        pht01 = P[0][1] + h12 * P[0][2]
        pht10 = P[0][1] + h02 * P[1][2]
        pht11 = P[1][1] + h12 * P[1][2]
        pht20 = P[0][2] + h02 * P[2][2]
        pht21 = P[1][2] + h12 * P[2][2]

        # K = PH^T S^-1 (3x2)
        k00 = pht00 * inv_s00 + pht01 * inv_s01
        k01 = pht00 * inv_s01 + pht01 * inv_s11
        k10 = pht10 * inv_s00 + pht11 * inv_s01
        k11 = pht10 * inv_s01 + pht11 * inv_s11
        k20 = pht20 * inv_s00 + pht21 * inv_s01
        k21 = pht20 * inv_s01 + pht21 * inv_s11

        ntx = tx + k00 * rx + k01 * ry
        nty = ty + k10 * rx + k11 * ry
        nyaw = wrap_angle(yaw + max(-0.08, min(0.08, k20 * rx + k21 * ry)))

        # Joseph form: A P A^T + K R K^T with A = I - K H.
        ikh00, ikh01, ikh02 = 1.0 - k00, -k01, -(k00 * h02 + k01 * h12)
        ikh10, ikh11, ikh12 = -k10, 1.0 - k11, -(k10 * h02 + k11 * h12)
        ikh20, ikh21, ikh22 = -k20, -k21, 1.0 - (k20 * h02 + k21 * h12)
        ikh = [[ikh00, ikh01, ikh02], [ikh10, ikh11, ikh12], [ikh20, ikh21, ikh22]]
        gain = ((k00, k01), (k10, k11), (k20, k21))
        ap = [[sum(row[m] * P[m][j] for m in range(3)) for j in range(3)] for row in ikh]
        new_p = [[0.0] * 3 for _ in range(3)]
        for i in range(3):
            for j in range(i, 3):
                noise = r_var * (gain[i][0] * gain[j][0] + gain[i][1] * gain[j][1])
                value = sum(ap[i][m] * ikh[j][m] for m in range(3)) + noise
                if not math.isfinite(value):
                    self.outliers_rejected += 1
                    return self.t_map_odom
                new_p[i][j] = new_p[j][i] = value
            new_p[i][i] = max(1e-6, new_p[i][i])

        # Direct motion-chord yaw update: locks heading tightly during straight/curved open-field runs!
        if self._chord_anchor is None:
            self._chord_anchor = (ax, ay, east, north, sigma_m)
        else:
            ax0, ay0, e0, n0, s0 = self._chord_anchor
            chord_o = math.hypot(ax - ax0, ay - ay0)
            if chord_o >= 0.65:
                ang_o = math.atan2(ay - ay0, ax - ax0)
                ang_m = math.atan2(north - n0, east - e0)
                meas_yaw = wrap_angle(ang_m - ang_o)
                sigma_chord_yaw = math.hypot(sigma_m, s0) / chord_o
                innov_yaw = wrap_angle(meas_yaw - nyaw)
                if abs(innov_yaw) <= max(0.35, 3.5 * sigma_chord_yaw):
                    s_yaw = new_p[2][2] + sigma_chord_yaw * sigma_chord_yaw
                    k_yaw = new_p[2][2] / s_yaw
                    nyaw = wrap_angle(nyaw + k_yaw * innov_yaw)
                    # The scalar yaw correction also attenuates its correlation
                    # with both translations. Updating P[2,2] alone can make P indefinite.
                    for i in (0, 1):
                        new_p[i][2] = new_p[2][i] = (1.0 - k_yaw) * new_p[i][2]
                    new_p[2][2] = max(1e-6, (1.0 - k_yaw) * new_p[2][2])
                    # Re-center translation around current antenna lever-arm with updated yaw
                    cn, sn = math.cos(nyaw), math.sin(nyaw)
                    ntx = 0.5 * ntx + 0.5 * (east - (cn * ax - sn * ay))
                    nty = 0.5 * nty + 0.5 * (north - (sn * ax + cn * ay))
                self._chord_anchor = (ax, ay, east, north, sigma_m)

        if not all(map(math.isfinite, (ntx, nty, nyaw))):
            self.outliers_rejected += 1
            return self.t_map_odom
        self._cov = new_p
        self._ekf_tf = SE2Transform(ntx, nty, nyaw)
        max_step = 0.14 if self.slam_degraded else 0.08
        alpha_p = 0.42 if is_tight else 0.22
        alpha_y = 0.28 if is_tight else 0.14
        self.t_map_odom = _blend_at_observation(
            self.t_map_odom,
            self._ekf_tf,
            (ax, ay),
            alpha_pos=alpha_p,
            alpha_yaw=alpha_y,
            max_step_m=max_step,
            max_step_rad=0.024,
        )
        self.mode = "RTK_FIXED" if is_tight else "GNSS_FUSED"
        self.updates_applied += 1
        return self.t_map_odom

    def mark_rtk_timeout(self) -> None:
        if self.aligned:
            self.mode = "INDOOR_ODOM_HOLD"

    def _solve_weighted_procrustes(self, *, min_span_m: float, terminal=None) -> Optional[tuple[SE2Transform, float, float]]:
        pts = self.samples if terminal is None else [*self.samples[:-1], terminal]
        if len(pts) < 3:
            return None
        max_span = max(
            math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            for i in range(len(pts))
            for j in range(i + 1, len(pts))
        )
        gps_span = max(math.hypot(p[3]-q[3], p[4]-q[4]) for i,p in enumerate(pts) for q in pts[i+1:])
        if min(max_span, gps_span) < min_span_m:
            return None

        weights = [1.0 / max(4e-4, p[5] * p[5]) for p in pts]
        tf: Optional[SE2Transform] = None
        for _ in range(3):
            w_sum = sum(weights)
            if w_sum <= 1e-9:
                return None
            mx_o = sum(w * p[0] for w, p in zip(weights, pts)) / w_sum
            my_o = sum(w * p[1] for w, p in zip(weights, pts)) / w_sum
            mx_e = sum(w * p[3] for w, p in zip(weights, pts)) / w_sum
            my_n = sum(w * p[4] for w, p in zip(weights, pts)) / w_sum
            s_cos = 0.0
            s_sin = 0.0
            for w, (ox, oy, _, ex, ny, _) in zip(weights, pts):
                dx_o, dy_o = ox - mx_o, oy - my_o
                dx_m, dy_m = ex - mx_e, ny - my_n
                s_cos += w * (dx_o * dx_m + dy_o * dy_m)
                s_sin += w * (dx_o * dy_m - dy_o * dx_m)
            if math.hypot(s_cos, s_sin) < 1e-8:
                return None
            yaw = math.atan2(s_sin, s_cos)
            c, s = math.cos(yaw), math.sin(yaw)
            tx = mx_e - (c * mx_o - s * my_o)
            ty = my_n - (s * mx_o + c * my_o)
            tf = SE2Transform(tx, ty, yaw)
            # Iteratively reweighted Huber weights to suppress single-epoch GPS noise during bootstrap
            new_weights: list[float] = []
            for ox, oy, _, ex, ny, sig in pts:
                pe, pn = tf.apply_point([ox, oy])
                err = math.hypot(pe - ex, pn - ny)
                base_w = 1.0 / max(4e-4, sig * sig)
                huber = 1.0 if err <= max(0.12, 2.5 * sig) else (max(0.12, 2.5 * sig) / max(1e-6, err))
                new_weights.append(base_w * huber)
            weights = new_weights

        assert tf is not None
        w_sum = sum(weights)
        w_sq_err = sum(
            w * ((tf.apply_point([ox, oy])[0] - ex) ** 2 + (tf.apply_point([ox, oy])[1] - ny) ** 2)
            for w, (ox, oy, _, ex, ny, _) in zip(weights, pts)
        )
        rms = math.sqrt(w_sq_err / max(1e-9, w_sum))
        mean_sig = sum(p[5] for p in pts) / len(pts)
        allowed_rms = max(self.max_rms_m, 1.8 * mean_sig)
        if rms > allowed_rms:
            return None
        yaw_std = max(math.radians(0.5), min(math.radians(6.0), rms / max(0.5, 0.5 * max_span)))
        return tf, round(rms, 4), yaw_std


def _bootstrap_grid_clear(grid, start, end, radius):
    """Test a conservative cover of the swept disk in the grid's own rotated frame."""
    width, height, resolution, origin, cells = grid
    c, s = math.cos(origin[2]), math.sin(origin[2])
    def grid_xy(point):
        x, y = point[0]-origin[0], point[1]-origin[1]
        return c*x+s*y, c*y-s*x

    x0, y0 = grid_xy(start)
    x1, y1 = grid_xy(end)
    ix0, ix1 = math.floor((min(x0,x1)-radius)/resolution), math.floor((max(x0,x1)+radius)/resolution)
    iy0, iy1 = math.floor((min(y0,y1)-radius)/resolution), math.floor((max(y0,y1)+radius)/resolution)
    if ix0 < 0 or iy0 < 0 or ix1 >= width or iy1 >= height:
        return False
    dx, dy = x1-x0, y1-y0
    length_sq = dx*dx+dy*dy
    limit_sq = (radius + resolution/math.sqrt(2))**2
    for iy in range(iy0,iy1+1):
        for ix in range(ix0,ix1+1):
            px, py = (ix+.5)*resolution-x0, (iy+.5)*resolution-y0
            t = max(0.,min(1.,(px*dx+py*dy)/length_sq))
            if (px-t*dx)**2+(py-t*dy)**2 <= limit_sq:
                cell = cells[iy*width+ix]
                if type(cell) is not int or not 0 <= cell <= 49:
                    return False
    return True


def plan_relocalization_bootstrap_vector(
    *,
    odom_x: float,
    odom_y: float,
    odom_yaw: float,
    scan_ranges: Optional[Sequence[Optional[float]]] = None,
    angle_min: float = -math.pi,
    angle_increment: Optional[float] = None,
    grid_dict: Optional[dict[str, Any]] = None,
    footprint_radius_m: float = 0.30,
    safety_margin_m: float = 0.32,
    bootstrap_dist_m: float = 1.05,
) -> Optional[dict[str, Any]]:
    """Deterministically select a collision-free short-baseline move in `odom` to lock single-antenna GPS yaw."""
    if not all(_finite(v) for v in (odom_x, odom_y, odom_yaw, angle_min, footprint_radius_m,
                                    safety_margin_m, bootstrap_dist_m)):
        return None
    if footprint_radius_m <= 0 or safety_margin_m < 0 or bootstrap_dist_m <= 0:
        return None
    if not isinstance(grid_dict,dict) or scan_ranges is None or len(scan_ranges)<3:
        return None
    width, height = grid_dict.get("width"), grid_dict.get("height")
    resolution = grid_dict.get("resolution")
    origin = grid_dict.get("origin")
    if (type(width) is not int or type(height) is not int or min(width,height)<1
            or not _finite(resolution) or resolution<=0
            or not isinstance(origin,(list,tuple)) or len(origin)!=3
            or not all(_finite(v) for v in origin)):
        return None
    try:
        cells = grid_cells_view(grid_dict)
    except ValueError:
        return None
    if len(cells)!=width*height:
        return None
    grid = (width,height,resolution,origin,cells)
    radius = footprint_radius_m + safety_margin_m
    reach = bootstrap_dist_m + radius
    inc = 2*math.pi/len(scan_ranges) if angle_increment is None else angle_increment
    if not _finite(inc) or inc<=0 or (len(scan_ranges)-1)*inc>2*math.pi+1e-6:
        return None
    rays = sorted(((angle_min+i*inc)%(2*math.pi), float(r)) for i,r in enumerate(scan_ranges)
                  if _finite(r) and r>0)
    if len(rays)<3:
        return None
    # Bound the unmeasured arc on the outside of the swept body. Unknown ranges carry no clearance.
    angular_limit = min(math.radians(5), max(resolution,.05)/reach)
    gaps = [b[0]-a[0] for a,b in zip(rays,rays[1:])]
    gaps.append(2*math.pi+rays[0][0]-rays[-1][0])
    if max(gaps)>angular_limit:
        return None
    candidate_rel_deg = [0.0, 20.0, -20.0, 40.0, -40.0, 65.0, -65.0, 95.0, -95.0, 135.0, -135.0, 180.0]
    best: Optional[tuple[float, list[float], float, float]] = None
    for rel_deg in candidate_rel_deg:
        rel_rad = math.radians(rel_deg)
        min_sector_r = math.inf
        for angle, measured in rays:
            cos_a, sin_a = math.cos(angle-rel_rad), abs(math.sin(angle-rel_rad))
            if cos_a<=0:
                required=radius
            elif radius*cos_a<=bootstrap_dist_m*sin_a:
                required=radius/sin_a
            else:
                required=bootstrap_dist_m*cos_a+math.sqrt(max(0.,radius**2-(bootstrap_dist_m*sin_a)**2))
            if measured<=required:
                break
            if cos_a>0 and abs(wrap_angle(angle-rel_rad))<=math.atan2(radius,bootstrap_dist_m):
                min_sector_r=min(min_sector_r,measured)
        else:
            if min_sector_r<reach+.25:
                continue
            world_yaw=wrap_angle(odom_yaw+rel_rad)
            gx=odom_x+bootstrap_dist_m*math.cos(world_yaw)
            gy=odom_y+bootstrap_dist_m*math.sin(world_yaw)
            if not _bootstrap_grid_clear(grid,(odom_x,odom_y),(gx,gy),radius):
                continue
            score=min(8.,min_sector_r)-.025*abs(rel_deg)
            candidate=(score,[round(gx,4),round(gy,4)],round(rel_deg,1),round(min_sector_r,3))
            if best is None or candidate[0]>best[0]:
                best=candidate

    if best is None:
        return None
    return {
        "goal_odom_xy": best[1],
        "relative_heading_deg": best[2],
        "sector_clearance_m": best[3],
        "bootstrap_distance_m": round(bootstrap_dist_m, 3),
    }
