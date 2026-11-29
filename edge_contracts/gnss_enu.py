"""WGS84 <-> ENU projection, /rtk/gngga NMEA JSON validation, and single-antenna SLAM odometry alignment."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Iterable, Optional

WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)

FIX_QUALITY_LABELS = {
    0: "NO_FIX",
    1: "SINGLE",
    2: "DGPS",
    4: "RTK_FIXED",
    5: "RTK_FLOAT",
}


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def wrap_angle(rad: float) -> float:
    return math.atan2(math.sin(rad), math.cos(rad))


def verify_nmea_checksum(sentence: str) -> bool:
    if not isinstance(sentence, str):
        return False
    text = sentence.strip()
    if not text.startswith("$"):
        return False
    star = text.rfind("*")
    if star < 0 or len(text) - star != 3:
        return False
    try:
        expected = int(text[star + 1 : star + 3], 16)
    except ValueError:
        return False
    acc = 0
    for ch in text[1:star]:
        acc ^= ord(ch)
    return acc == expected


def format_gngga(
    lat_deg: float,
    lon_deg: float,
    alt_m: float,
    *,
    fix_quality: int = 4,
    satellites: int = 22,
    hdop: float = 0.7,
    diff_age_s: Optional[float] = 0.8,
    utc_hms: str = "083000.00",
) -> str:
    """Build a standard checksummed $GNGGA sentence matching rtk_gnss_driver."""
    if fix_quality == 0:
        body = f"GNGGA,{utc_hms},,,,,0,00,99.9,0.000,M,0.0,M,,"
    else:
        ns = "N" if lat_deg >= 0 else "S"
        ew = "E" if lon_deg >= 0 else "W"
        alat, alon = abs(lat_deg), abs(lon_deg)
        lat_d = int(alat)
        lat_m = (alat - lat_d) * 60.0
        lon_d = int(alon)
        lon_m = (alon - lon_d) * 60.0
        age_str = f"{diff_age_s:.1f}" if diff_age_s is not None else ""
        body = (
            f"GNGGA,{utc_hms},{lat_d:02d}{lat_m:010.7f},{ns},"
            f"{lon_d:03d}{lon_m:010.7f},{ew},{int(fix_quality)},"
            f"{int(satellites):02d},{hdop:.2f},{alt_m:.3f},M,0.0,M,{age_str},0001"
        )
    acc = 0
    for ch in body:
        acc ^= ord(ch)
    return f"${body}*{acc:02X}"


def _ddm_to_deg(text: str, is_lon: bool) -> Optional[float]:
    if not text:
        return None
    d_len = 3 if is_lon else 2
    if len(text) < d_len + 2:
        return None
    try:
        deg = float(text[:d_len])
        minutes = float(text[d_len:])
    except ValueError:
        return None
    if not (0.0 <= minutes < 60.0):
        return None
    return deg + minutes / 60.0


@dataclass(frozen=True)
class RtkGgaObservation:
    fix_quality: int
    quality_label: str
    latitude: float
    longitude: float
    altitude: float
    satellites: int
    hdop: float
    diff_age: Optional[float]
    admitted_tight: bool


def parse_rtk_gngga_json(
    raw_json: str,
    *,
    max_hdop: float = 2.5,
    max_diff_age_s: float = 5.0,
) -> RtkGgaObservation:
    """Validate the exact JSON payload published on /rtk/gngga by rtk_gnss_driver."""
    if not isinstance(raw_json, str) or not 2 <= len(raw_json) <= 4096:
        raise ValueError("invalid_rtk_json_size")
    payload = json.loads(raw_json)
    if not isinstance(payload, dict):
        raise ValueError("invalid_rtk_json_object")
    sentence = payload.get("gngga")
    if not isinstance(sentence, str) or not verify_nmea_checksum(sentence):
        raise ValueError("invalid_gngga_checksum")
    star = sentence.rfind("*")
    fields = sentence[1:star].split(",")
    if len(fields) < 14 or not fields[0].endswith("GGA"):
        raise ValueError("invalid_gngga_fields")
    try:
        quality = int(fields[6] or "0")
        sats = int(fields[7] or "0")
        hdop = float(fields[8] or "99.9")
        diff_age = float(fields[13]) if fields[13] else None
    except ValueError as exc:
        raise ValueError("invalid_gngga_numbers") from exc

    if quality == 0:
        return RtkGgaObservation(
            fix_quality=0,
            quality_label="NO_FIX",
            latitude=0.0,
            longitude=0.0,
            altitude=0.0,
            satellites=sats,
            hdop=hdop,
            diff_age=diff_age,
            admitted_tight=False,
        )

    nmea_lat = _ddm_to_deg(fields[2], is_lon=False)
    nmea_lon = _ddm_to_deg(fields[4], is_lon=True)
    if nmea_lat is None or nmea_lon is None:
        raise ValueError("missing_gngga_coordinates")
    if fields[3].upper() == "S":
        nmea_lat = -nmea_lat
    elif fields[3].upper() != "N":
        raise ValueError("invalid_lat_hemisphere")
    if fields[5].upper() == "W":
        nmea_lon = -nmea_lon
    elif fields[5].upper() != "E":
        raise ValueError("invalid_lon_hemisphere")
    try:
        nmea_alt = float(fields[9])
    except ValueError as exc:
        raise ValueError("invalid_gngga_altitude") from exc

    lla = payload.get("lla")
    if lla is not None:
        if (
            not isinstance(lla, list)
            or len(lla) != 3
            or not all(_finite(v) for v in lla)
            or abs(lla[0] - nmea_lat) > 1e-4
            or abs(lla[1] - nmea_lon) > 1e-4
            or abs(lla[2] - nmea_alt) > 0.25
        ):
            raise ValueError("rtk_lla_nmea_mismatch")
        lat, lon, alt = float(lla[0]), float(lla[1]), float(lla[2])
    else:
        lat, lon, alt = nmea_lat, nmea_lon, nmea_alt

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and -500.0 <= alt <= 9000.0):
        raise ValueError("rtk_coordinates_out_of_range")

    admitted = bool(
        quality == 4
        and sats >= 6
        and 0.0 < hdop <= max_hdop
        and (diff_age is None or 0.0 <= diff_age <= max_diff_age_s)
    )
    return RtkGgaObservation(
        fix_quality=quality,
        quality_label=FIX_QUALITY_LABELS.get(quality, f"QUALITY_{quality}"),
        latitude=lat,
        longitude=lon,
        altitude=alt,
        satellites=sats,
        hdop=hdop,
        diff_age=diff_age,
        admitted_tight=admitted,
    )


def _lla_to_ecef(lat_deg: float, lon_deg: float, alt_m: float) -> tuple[float, float, float]:
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    slat, clat = math.sin(lat), math.cos(lat)
    slon, clon = math.sin(lon), math.cos(lon)
    n_rad = WGS84_A / math.sqrt(1.0 - WGS84_E2 * slat * slat)
    x = (n_rad + alt_m) * clat * clon
    y = (n_rad + alt_m) * clat * slon
    z = (n_rad * (1.0 - WGS84_E2) + alt_m) * slat
    return x, y, z


def lla_to_enu(
    lat_deg: float,
    lon_deg: float,
    alt_m: float,
    origin_lla: Iterable[float],
) -> tuple[float, float, float]:
    """Convert WGS84 (lat, lon, alt) to local East-North-Up metres around origin_lla."""
    lat0_deg, lon0_deg, alt0_m = (float(v) for v in origin_lla)
    if not (-90.0 <= lat_deg <= 90.0 and -180.0 <= lon_deg <= 180.0):
        raise ValueError("invalid_wgs84_target")
    x, y, z = _lla_to_ecef(lat_deg, lon_deg, alt_m)
    x0, y0, z0 = _lla_to_ecef(lat0_deg, lon0_deg, alt0_m)
    dx, dy, dz = x - x0, y - y0, z - z0
    lat0 = math.radians(lat0_deg)
    lon0 = math.radians(lon0_deg)
    slat, clat = math.sin(lat0), math.cos(lat0)
    slon, clon = math.sin(lon0), math.cos(lon0)
    east = -slon * dx + clon * dy
    north = -slat * clon * dx - slat * slon * dy + clat * dz
    up = clat * clon * dx + clat * slon * dy + slat * dz
    return east, north, up


def enu_to_lla(
    east_m: float,
    north_m: float,
    up_m: float,
    origin_lla: Iterable[float],
) -> tuple[float, float, float]:
    """Convert local ENU metres back to WGS84 (lat_deg, lon_deg, alt_m)."""
    lat0_deg, lon0_deg, alt0_m = (float(v) for v in origin_lla)
    x0, y0, z0 = _lla_to_ecef(lat0_deg, lon0_deg, alt0_m)
    lat0 = math.radians(lat0_deg)
    lon0 = math.radians(lon0_deg)
    slat, clat = math.sin(lat0), math.cos(lat0)
    slon, clon = math.sin(lon0), math.cos(lon0)
    dx = -slon * east_m - slat * clon * north_m + clat * clon * up_m
    dy = clon * east_m - slat * slon * north_m + clat * slon * up_m
    dz = clat * north_m + slat * up_m
    x, y, z = x0 + dx, y0 + dy, z0 + dz
    p = math.hypot(x, y)
    lon = math.atan2(y, x)
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    alt = 0.0
    for _ in range(6):
        s = math.sin(lat)
        n_rad = WGS84_A / math.sqrt(1.0 - WGS84_E2 * s * s)
        alt = p / max(1e-12, math.cos(lat)) - n_rad
        lat = math.atan2(z, p * (1.0 - WGS84_E2 * n_rad / max(1e-6, n_rad + alt)))
    return math.degrees(lat), math.degrees(lon), alt


@dataclass(frozen=True)
class SE2Transform:
    """2D rigid transform p_target = R(yaw) * p_source + [tx, ty]."""

    tx: float = 0.0
    ty: float = 0.0
    yaw: float = 0.0

    @classmethod
    def from_list(cls, values: Optional[Iterable[float]]) -> "SE2Transform":
        if values is None:
            return cls()
        vals = [float(v) for v in values]
        if len(vals) != 3 or not all(math.isfinite(v) for v in vals):
            raise ValueError("invalid_se2_transform")
        return cls(vals[0], vals[1], wrap_angle(vals[2]))

    def to_list(self) -> list[float]:
        return [round(self.tx, 5), round(self.ty, 5), round(self.yaw, 6)]

    def is_identity(self, tol_m: float = 1e-4, tol_rad: float = 1e-4) -> bool:
        return math.hypot(self.tx, self.ty) <= tol_m and abs(wrap_angle(self.yaw)) <= tol_rad

    def apply_point(self, xy: Iterable[float]) -> list[float]:
        px, py = float(xy[0]), float(xy[1])
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        return [c * px - s * py + self.tx, s * px + c * py + self.ty]

    def apply_pose(self, pose: dict) -> dict:
        nx, ny = self.apply_point([pose["x"], pose["y"]])
        out = dict(pose, x=nx, y=ny)
        if _finite(pose.get("yaw")):
            out["yaw"] = wrap_angle(float(pose["yaw"]) + self.yaw)
        return out

    def inverse(self) -> "SE2Transform":
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        itx = -(c * self.tx + s * self.ty)
        ity = s * self.tx - c * self.ty
        return SE2Transform(itx, ity, wrap_angle(-self.yaw))

    def transform_grid_origin(self, origin: Iterable[float]) -> list[float]:
        ox, oy, oyaw = (float(v) for v in origin)
        nx, ny = self.apply_point([ox, oy])
        return [round(nx, 5), round(ny, 5), round(wrap_angle(oyaw + self.yaw), 6)]


def blend_se2(
    current: SE2Transform,
    target: SE2Transform,
    *,
    alpha_pos: float = 0.25,
    alpha_yaw: float = 0.15,
    max_step_m: float = 0.08,
    max_step_rad: float = 0.015,
) -> SE2Transform:
    dx = (target.tx - current.tx) * alpha_pos
    dy = (target.ty - current.ty) * alpha_pos
    step_d = math.hypot(dx, dy)
    if step_d > max_step_m and step_d > 1e-12:
        scale = max_step_m / step_d
        dx *= scale
        dy *= scale
    dyaw = wrap_angle(target.yaw - current.yaw) * alpha_yaw
    if abs(dyaw) > max_step_rad:
        dyaw = math.copysign(max_step_rad, dyaw)
    return SE2Transform(current.tx + dx, current.ty + dy, wrap_angle(current.yaw + dyaw))


class SingleAntennaRtkAligner:
    """Fuse continuous SLAM odometry (FAST-LIVO2 / LIO-SAM / RTAB-Map / Wheel) with single-antenna RTK Fixed ENU."""

    def __init__(
        self,
        origin_lla: Iterable[float],
        *,
        lever_arm_xy: tuple[float, float] = (0.0, 0.0),
        min_span_m: float = 1.20,
        max_rms_m: float = 0.18,
        initial_transform: Optional[SE2Transform] = None,
    ) -> None:
        self.origin_lla = tuple(float(v) for v in origin_lla)
        self.lever_arm_xy = (float(lever_arm_xy[0]), float(lever_arm_xy[1]))
        self.min_span_m = float(min_span_m)
        self.max_rms_m = float(max_rms_m)
        self.t_map_odom = initial_transform or SE2Transform()
        self.aligned = initial_transform is not None
        self.mode = "PRIOR_ALIGNED" if self.aligned else "UNALIGNED"
        self.samples: list[tuple[float, float, float, float, float]] = []
        self.last_rms_m: Optional[float] = 0.0 if self.aligned else None
        self.last_fix: Optional[RtkGgaObservation] = None
        self.last_enu: Optional[list[float]] = None
        self.updates_applied = 0

    def _antenna_in_odom(self, odom_x: float, odom_y: float, odom_yaw: float) -> tuple[float, float]:
        lx, ly = self.lever_arm_xy
        c, s = math.cos(odom_yaw), math.sin(odom_yaw)
        return odom_x + c * lx - s * ly, odom_y + s * lx + c * ly

    def observe_rtk(
        self,
        obs: RtkGgaObservation,
        *,
        odom_x: float,
        odom_y: float,
        odom_yaw: float,
    ) -> SE2Transform:
        self.last_fix = obs
        if not obs.admitted_tight:
            if self.aligned:
                self.mode = "RTK_FLOAT_HOLD" if obs.fix_quality == 5 else "INDOOR_ODOM_HOLD"
            return self.t_map_odom

        east, north, _ = lla_to_enu(obs.latitude, obs.longitude, obs.altitude, self.origin_lla)
        self.last_enu = [round(east, 4), round(north, 4)]
        ax, ay = self._antenna_in_odom(odom_x, odom_y, odom_yaw)

        if not self.samples or math.hypot(ax - self.samples[-1][0], ay - self.samples[-1][1]) >= 0.20:
            self.samples.append((ax, ay, odom_yaw, east, north))
            if len(self.samples) > 48:
                self.samples.pop(0)

        if not self.aligned:
            solved = self._solve_procrustes()
            if solved is not None:
                self.t_map_odom, self.last_rms_m = solved
                self.aligned = True
                self.mode = "RTK_FIXED"
                self.updates_applied += 1
            else:
                self.mode = "RTK_ALIGNING_YAW"
            return self.t_map_odom

        # Smooth drift correction in aligned RTK_FIXED mode:
        # Refine yaw when recent chord >= min_span_m, otherwise update translation smoothly.
        recent_fit = self._solve_procrustes(window=16)
        target_yaw = recent_fit[0].yaw if recent_fit is not None else self.t_map_odom.yaw
        c, s = math.cos(target_yaw), math.sin(target_yaw)
        target_tx = east - (c * ax - s * ay)
        target_ty = north - (s * ax + c * ay)
        target = SE2Transform(target_tx, target_ty, target_yaw)
        self.t_map_odom = blend_se2(self.t_map_odom, target)
        self.mode = "RTK_FIXED"
        self.updates_applied += 1
        return self.t_map_odom

    def mark_rtk_timeout(self) -> None:
        if self.aligned:
            self.mode = "INDOOR_ODOM_HOLD"

    def _solve_procrustes(self, window: Optional[int] = None) -> Optional[tuple[SE2Transform, float]]:
        pts = self.samples[-window:] if window else self.samples
        if len(pts) < 4:
            return None
        max_span = max(
            math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            for i in range(len(pts))
            for j in range(i + 1, len(pts))
        )
        if max_span < self.min_span_m:
            return None
        mx_o = sum(p[0] for p in pts) / len(pts)
        my_o = sum(p[1] for p in pts) / len(pts)
        mx_e = sum(p[3] for p in pts) / len(pts)
        my_n = sum(p[4] for p in pts) / len(pts)
        s_cos = 0.0
        s_sin = 0.0
        for ox, oy, _, ex, ny in pts:
            dx_o, dy_o = ox - mx_o, oy - my_o
            dx_m, dy_m = ex - mx_e, ny - my_n
            s_cos += dx_o * dx_m + dy_o * dy_m
            s_sin += dx_o * dy_m - dy_o * dx_m
        if math.hypot(s_cos, s_sin) < 1e-6:
            return None
        yaw = math.atan2(s_sin, s_cos)
        c, s = math.cos(yaw), math.sin(yaw)
        tx = mx_e - (c * mx_o - s * my_o)
        ty = my_n - (s * mx_o + c * my_o)
        tf = SE2Transform(tx, ty, yaw)
        sq_err = sum(
            (tf.apply_point([ox, oy])[0] - ex) ** 2 + (tf.apply_point([ox, oy])[1] - ny) ** 2
            for ox, oy, _, ex, ny in pts
        )
        rms = math.sqrt(sq_err / len(pts))
        if rms > self.max_rms_m:
            return None
        return tf, round(rms, 4)


def snap_enu_to_walk_graph(
    east_m: float,
    north_m: float,
    walk_graph: dict,
    *,
    min_steppable: float = 0.70,
    max_snap_m: float = 12.0,
    surface_steppable: Optional[dict[str, float]] = None,
) -> dict:
    """Snap a map-ENU GNSS coordinate onto the nearest admissible walkway segment."""
    nodes = {k: [float(v[0]), float(v[1])] for k, v in (walk_graph.get("nodes") or {}).items()}
    edges = walk_graph.get("edges") or []
    step_lut = surface_steppable or {
        "paved": 1.0,
        "indoor": 1.0,
        "survey_footpath": 0.96,
        "gravel": 0.74,
        "curb_step": 0.48,
        "steep_rough": 0.30,
    }
    best = None
    best_rejected = None
    for edge in edges:
        u, v = edge.get("from"), edge.get("to")
        if u not in nodes or v not in nodes:
            continue
        surf = edge.get("surface", "paved")
        step_val = float(edge.get("steppable", step_lut.get(surf, 1.0)))
        ax, ay = nodes[u]
        bx, by = nodes[v]
        dx, dy = bx - ax, by - ay
        denom = dx * dx + dy * dy
        t = min(1.0, max(0.0, ((east_m - ax) * dx + (north_m - ay) * dy) / denom)) if denom > 1e-12 else 0.0
        px, py = ax + t * dx, ay + t * dy
        dist = math.hypot(east_m - px, north_m - py)
        candidate = (dist, [round(px, 3), round(py, 3)], surf, u, v, step_val)
        if step_val < min_steppable:
            if best_rejected is None or dist < best_rejected[0]:
                best_rejected = candidate
            continue
        if best is None or dist < best[0]:
            best = candidate

    if best is None or best[0] > max_snap_m:
        nearest_dist = round(best[0], 2) if best else (round(best_rejected[0], 2) if best_rejected else None)
        reason = "gnss_terrain_blocked" if (best_rejected and best_rejected[0] <= max_snap_m) else "gnss_off_network"
        return {
            "admitted": False,
            "reason": reason,
            "raw_enu": [round(east_m, 3), round(north_m, 3)],
            "snap_distance_m": nearest_dist,
            "max_snap_m": max_snap_m,
        }

    dist, snapped_xy, surf, u, v, step_val = best
    return {
        "admitted": True,
        "raw_enu": [round(east_m, 3), round(north_m, 3)],
        "snapped_xy": snapped_xy,
        "snap_distance_m": round(dist, 3),
        "surface": surf,
        "steppable": round(step_val, 3),
        "edge": [u, v],
    }
