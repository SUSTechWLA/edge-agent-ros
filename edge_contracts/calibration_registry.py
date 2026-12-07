"""Versioned active calibration registry, periodic recalibration lifecycle, and RGB-LiDAR projector.

Pure Python standard library (+ edge_contracts.spatial_facts) so every layer
(calibration providers, perception bridges, and console observers) shares one
auditable contract without importing private provider internals or ROS bindings.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import time
from typing import Any, Iterable, Sequence

from edge_contracts.spatial_facts import rotation

ACTIVE_CALIBRATION_SCHEMA_VERSION = 1
DEFAULT_RECALIBRATION_INTERVAL_DAYS = 30.0
DEFAULT_ACTIVE_CALIBRATION_PATH = "/var/lib/edge-calibration/active_calibration.json"


def _finite(v: Any) -> bool:
    return type(v) in (int, float) and math.isfinite(float(v))


def _canonical_json_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def normalize_camera_intrinsics(
    raw: Any,
    *,
    width: int | None = None,
    height: int | None = None,
    distortion_model: str = "plumb_bob",
    d: Sequence[float] | None = None,
    frame: str = "camera_color_optical_frame",
    source: str = "camera_info",
) -> dict[str, Any] | None:
    """Normalize K matrix (flat 9-elem, 3x3 list, or dict) into a canonical pinhole dict."""
    if raw is None:
        return None
    fx = fy = cx = cy = None
    w = width
    h = height
    dist_model = distortion_model
    dist_coeffs: list[float] = list(d) if d is not None else []
    src = source
    frm = frame

    if isinstance(raw, dict):
        if "k" in raw and isinstance(raw["k"], (list, tuple)):
            inner = normalize_camera_intrinsics(
                raw["k"],
                width=raw.get("width", w),
                height=raw.get("height", h),
                distortion_model=str(raw.get("distortion_model") or raw.get("lens_model") or dist_model),
                d=raw.get("d") if raw.get("d") is not None else dist_coeffs,
                frame=str(raw.get("frame") or frm),
                source=str(raw.get("source") or src),
            )
            return inner
        fx, fy, cx, cy = raw.get("fx"), raw.get("fy"), raw.get("cx"), raw.get("cy")
        w = raw.get("width", w)
        h = raw.get("height", h)
        dist_model = str(raw.get("distortion_model") or raw.get("lens_model") or dist_model)
        if raw.get("d") is not None:
            dist_coeffs = [float(v) for v in raw["d"] if _finite(v)]
        frm = str(raw.get("frame") or frm)
        src = str(raw.get("source") or src)
    elif isinstance(raw, (list, tuple)):
        if len(raw) == 9 and all(_finite(v) for v in raw):
            fx, cx, fy, cy = float(raw[0]), float(raw[2]), float(raw[4]), float(raw[5])
        elif len(raw) == 3 and all(isinstance(row, (list, tuple)) and len(row) == 3 for row in raw):
            fx = float(raw[0][0])
            cx = float(raw[0][2])
            fy = float(raw[1][1])
            cy = float(raw[1][2])

    if not all(_finite(v) for v in (fx, fy, cx, cy)):
        return None
    fx_f, fy_f, cx_f, cy_f = float(fx), float(fy), float(cx), float(cy)
    if fx_f <= 1.0 or fy_f <= 1.0 or cx_f < 0.0 or cy_f < 0.0:
        return None
    out: dict[str, Any] = {
        "fx": round(fx_f, 6),
        "fy": round(fy_f, 6),
        "cx": round(cx_f, 6),
        "cy": round(cy_f, 6),
        "distortion_model": str(dist_model or "plumb_bob"),
        "d": [round(float(v), 8) for v in dist_coeffs[:8] if _finite(v)],
        "frame": str(frm or "camera_color_optical_frame"),
        "source": str(src or "camera_info"),
    }
    if isinstance(w, int) and w > 0:
        out["width"] = w
    if isinstance(h, int) and h > 0:
        out["height"] = h
    return out


def normalize_extrinsic_transform(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one LiDAR -> Camera rigid transform."""
    if not isinstance(raw, dict):
        raise ValueError("extrinsic_not_dict")
    t = raw.get("translation_m")
    q = raw.get("rotation_xyzw")
    if (
        not isinstance(t, (list, tuple))
        or len(t) != 3
        or not isinstance(q, (list, tuple))
        or len(q) != 4
    ):
        raise ValueError("extrinsic_missing_translation_or_quaternion")
    t_vals = [float(v) for v in t]
    q_vals = [float(v) for v in q]
    rows = rotation(t_vals, q_vals)
    parent = str(raw.get("parent_frame") or "camera_color_optical_frame")
    child = str(raw.get("child_frame") or "front_mid360")
    out: dict[str, Any] = {
        "parent_frame": parent,
        "child_frame": child,
        "direction": f"{child} -> {parent}",
        "translation_m": [round(v, 7) for v in t_vals],
        "rotation_xyzw": [round(v, 8) for v in q_vals],
        "matrix_3x4": [[round(float(c), 8) for c in row] for row in rows],
    }
    for opt in ("holdout_rms_m", "holdout_max_m", "fit_rms_m", "holdout_rms_mm", "holdout_max_mm"):
        if _finite(raw.get(opt)):
            out[opt] = round(float(raw[opt]), 6)
    return out


def normalize_gnss_extrinsics(raw: Any) -> dict[str, Any] | None:
    """Validate and normalize GNSS antenna lever-arm extrinsics relative to base_foot."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("gnss_extrinsics_not_dict")
    lever = raw.get("lever_arm_m") or raw.get("translation_m")
    if not isinstance(lever, (list, tuple)) or len(lever) not in (2, 3) or not all(_finite(v) for v in lever):
        raise ValueError("gnss_extrinsics_invalid_lever_arm")
    lx = float(lever[0])
    ly = float(lever[1])
    lz = float(lever[2]) if len(lever) == 3 else 0.32
    if math.hypot(lx, ly) > 3.0 or abs(lz) > 3.0:
        raise ValueError("gnss_extrinsics_lever_arm_out_of_bounds")
    std_m = float(raw["lever_arm_std_m"]) if _finite(raw.get("lever_arm_std_m")) else 0.015
    out: dict[str, Any] = {
        "parent_frame": str(raw.get("parent_frame") or "base_foot"),
        "antenna_frame": str(raw.get("antenna_frame") or "gnss_antenna"),
        "lever_arm_m": [round(lx, 5), round(ly, 5), round(lz, 5)],
        "lever_arm_std_m": round(max(0.002, min(0.5, std_m)), 5),
        "dual_antenna": bool(raw.get("dual_antenna", False)),
    }
    if _finite(raw.get("heading_offset_rad")):
        out["heading_offset_rad"] = round(float(raw["heading_offset_rad"]), 6)
    return out


def build_active_calibration_record(
    *,
    calibration_revision: str,
    transforms: dict[str, dict[str, Any]] | None = None,
    camera_intrinsics: Any = None,
    gnss_extrinsics: Any = None,
    robot_id: str | None = None,
    environment: str = "hardware",
    task_id: str | None = None,
    method: str = "four_hole_board",
    sensors: dict[str, Any] | None = None,
    validation: dict[str, Any] | None = None,
    previous_record: dict[str, Any] | None = None,
    published_at_unix: float | None = None,
    recalibration_interval_days: float = DEFAULT_RECALIBRATION_INTERVAL_DAYS,
    verified: bool = True,
) -> dict[str, Any]:
    """Build a canonical active calibration publication record supporting periodic recalibration."""
    if not isinstance(calibration_revision, str) or not calibration_revision.strip():
        raise ValueError("calibration_revision_required")
    now_unix = float(time.time() if published_at_unix is None else published_at_unix)
    published_utc = datetime.fromtimestamp(now_unix, tz=timezone.utc).isoformat().replace("+00:00", "Z")

    prev_rev = None
    prev_count = 0
    merged_extrinsics: dict[str, dict[str, Any]] = {}
    merged_intrinsics: dict[str, Any] | None = None
    merged_gnss: dict[str, Any] | None = None

    if isinstance(previous_record, dict) and previous_record.get("schema_version") == ACTIVE_CALIBRATION_SCHEMA_VERSION:
        prev_rev = previous_record.get("calibration_revision")
        prev_count = int(previous_record.get("calibration_history_count") or 0)
        if isinstance(previous_record.get("extrinsics"), dict):
            for role, tf in previous_record["extrinsics"].items():
                try:
                    merged_extrinsics[str(role)] = normalize_extrinsic_transform(tf)
                except ValueError:
                    pass
        merged_intrinsics = normalize_camera_intrinsics(previous_record.get("camera_intrinsics"))
        try:
            merged_gnss = normalize_gnss_extrinsics(previous_record.get("gnss_extrinsics"))
        except ValueError:
            merged_gnss = None

    if isinstance(transforms, dict):
        for role, tf in transforms.items():
            merged_extrinsics[str(role)] = normalize_extrinsic_transform(tf)

    if camera_intrinsics is not None:
        norm_cam = normalize_camera_intrinsics(camera_intrinsics)
        if norm_cam is not None:
            merged_intrinsics = norm_cam

    if gnss_extrinsics is not None:
        merged_gnss = normalize_gnss_extrinsics(gnss_extrinsics)

    history_count = prev_count + (0 if prev_rev == calibration_revision else 1)
    interval_days = float(recalibration_interval_days)
    if not math.isfinite(interval_days) or interval_days <= 0.0:
        interval_days = DEFAULT_RECALIBRATION_INTERVAL_DAYS

    record: dict[str, Any] = {
        "schema_version": ACTIVE_CALIBRATION_SCHEMA_VERSION,
        "verified": bool(verified),
        "calibration_revision": calibration_revision.strip(),
        "published_at_utc": published_utc,
        "published_at_unix": round(now_unix, 3),
        "recalibration_interval_days": round(interval_days, 2),
        "calibration_history_count": max(1, history_count),
        "previous_revision": prev_rev if prev_rev != calibration_revision.strip() else previous_record.get("previous_revision") if isinstance(previous_record, dict) else None,
        "robot_id": str(robot_id or (previous_record or {}).get("robot_id") or ""),
        "environment": str(environment or "hardware"),
        "task_id": str(task_id or ""),
        "method": str(method or "four_hole_board"),
        "camera_intrinsics": merged_intrinsics,
        "extrinsics": merged_extrinsics,
        "sensors": dict(sensors or {}),
        "validation": dict(validation or {}),
    }
    if merged_gnss is not None:
        record["gnss_extrinsics"] = merged_gnss
    record["record_sha256"] = hashlib.sha256(_canonical_json_bytes(record)).hexdigest()
    return record


def validate_active_calibration_record(record: Any) -> dict[str, Any]:
    """Validate an active calibration payload loaded from disk or IPC."""
    if not isinstance(record, dict) or record.get("schema_version") != ACTIVE_CALIBRATION_SCHEMA_VERSION:
        raise ValueError("invalid_active_calibration_schema")
    if record.get("verified") is not True:
        raise ValueError("active_calibration_not_verified")
    rev = record.get("calibration_revision")
    if not isinstance(rev, str) or not rev.strip():
        raise ValueError("missing_calibration_revision")
    pub_unix = record.get("published_at_unix")
    if not _finite(pub_unix) or float(pub_unix) <= 0.0:
        raise ValueError("invalid_published_at_unix")
    extrinsics = record.get("extrinsics")
    if not isinstance(extrinsics, dict):
        raise ValueError("invalid_extrinsics_map")
    normalized_ext = {str(role): normalize_extrinsic_transform(tf) for role, tf in extrinsics.items()}
    cam = record.get("camera_intrinsics")
    norm_cam = normalize_camera_intrinsics(cam) if cam is not None else None
    gnss_raw = record.get("gnss_extrinsics")
    norm_gnss = normalize_gnss_extrinsics(gnss_raw) if gnss_raw is not None else None
    out = dict(record)
    out["extrinsics"] = normalized_ext
    out["camera_intrinsics"] = norm_cam
    if norm_gnss is not None:
        out["gnss_extrinsics"] = norm_gnss
    return out


def write_active_calibration(path: str | Path, record: dict[str, Any], *, reader_gid: int | None = None) -> Path:
    """Atomically write a validated active calibration record to disk."""
    validated = validate_active_calibration_record(record)
    target = Path(path)
    if reader_gid is not None and (os.name != "posix" or type(reader_gid) is not int or not 0 <= reader_gid < 2**32-1):
        raise ValueError("invalid_active_calibration_reader_gid")
    if reader_gid is None and os.name == "posix":
        import stat
        try:
            previous = target.lstat()
        except FileNotFoundError:
            previous = None
        if previous and stat.S_ISREG(previous.st_mode) and stat.S_IMODE(previous.st_mode) == 0o640:
            reader_gid = previous.st_gid
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(validated, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".active-cal-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            if reader_gid is not None:
                os.fchown(handle.fileno(), -1, reader_gid)
                os.fchmod(handle.fileno(), 0o640)
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def load_active_calibration(path: str | Path) -> dict[str, Any] | None:
    """Read and validate active_calibration.json if present; return None if missing or invalid."""
    target = Path(path)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_bytes().decode("utf-8"))
        return validate_active_calibration_record(raw)
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return None


def evaluate_calibration_lifecycle(
    record: dict[str, Any] | None,
    *,
    now_unix: float | None = None,
    recalibration_interval_days: float | None = None,
    has_live_colored_cloud: bool = False,
    has_live_rgb: bool = False,
    has_live_front_lidar: bool = False,
) -> dict[str, Any]:
    """Compute operator-facing calibration status, RGB-LiDAR fusion readiness, and periodic recalibration hint."""
    interval = (
        float(recalibration_interval_days)
        if _finite(recalibration_interval_days) and float(recalibration_interval_days) > 0.0
        else float((record or {}).get("recalibration_interval_days") or DEFAULT_RECALIBRATION_INTERVAL_DAYS)
    )
    if not record or not record.get("extrinsics"):
        return {
            "state": "uncalibrated_nominal",
            "rgb_lidar_fused": False,
            "revision": None,
            "calibrated_at": None,
            "age_days": None,
            "recalibration_interval_days": round(interval, 1),
            "recalibration_due": True,
            "history_count": int((record or {}).get("calibration_history_count") or 0),
            "previous_revision": None,
            "intrinsics_source": (record or {}).get("camera_intrinsics", {}).get("source") if isinstance((record or {}).get("camera_intrinsics"), dict) else "camera_info_nominal",
            "extrinsics_source": "nominal_urdf",
            "holdout_rms_mm": None,
            "reason_code": "no_verified_calibration",
            "short_status": "点云与 RGB 未融合（未完成标定）",
            "notice": (
                "当前尚未完成相机-雷达标定，点云与 RGB 尚未真彩融合（仅按标称安装外参渲染）。"
                "标定属周期性维护，长期运行出现机械形变后需重新标定；完成标定后将自动刷新内外参并开启点云真彩融合。"
            ),
        }

    now = float(time.time() if now_unix is None else now_unix)
    pub_unix = float(record.get("published_at_unix") or now)
    age_days = max(0.0, (now - pub_unix) / 86400.0)
    rev = str(record.get("calibration_revision") or "")
    hist_count = int(record.get("calibration_history_count") or 1)
    due = age_days >= interval
    state = "recalibration_recommended" if due else "calibrated"

    val = record.get("validation") or {}
    rms_mm = val.get("holdout_rms_mm")
    if rms_mm is None and _finite(val.get("holdout_rms_m")):
        rms_mm = round(float(val["holdout_rms_m"]) * 1000.0, 2)
    elif _finite(rms_mm):
        rms_mm = round(float(rms_mm), 2)
    else:
        rms_mm = None

    cam_src = (
        record["camera_intrinsics"].get("source", "calibrated_joint")
        if isinstance(record.get("camera_intrinsics"), dict)
        else "camera_info_live"
    )
    rms_text = f" · 留出误差 {rms_mm:.2f} mm" if rms_mm is not None else ""
    if due:
        reason_code = "mechanical_wear_interval_exceeded"
        short_status = f"建议定期复标定 · {rev}（已用 {age_days:.1f} 天）"
        notice = (
            f"当前沿用第 {hist_count} 次标定版本 {rev}（已使用 {age_days:.1f} 天，超过 {interval:.0f} 天建议周期{rms_text}）。"
            "长期运行机械损耗可能导致像素投影偏移，建议重新标定；完成后将自动热刷新内外参并继续真彩融合。"
        )
    elif has_live_colored_cloud:
        reason_code = "calibrated_rgb_fused"
        short_status = f"点云与 RGB 已真彩融合 · {rev}"
        notice = (
            f"已热加载第 {hist_count} 次标定版本 {rev}（{age_days:.1f} 天前{rms_text}），"
            f"最新内外参已生效并驱动前 Mid-360 与 D435 真彩融合（每 {interval:.0f} 天建议定期复标定）。"
        )
    else:
        missing = []
        if not has_live_rgb:
            missing.append("D435 RGB")
        if not has_live_front_lidar:
            missing.append("前 Mid-360")
        wait_what = "、".join(missing) if missing else "同帧同步观测"
        reason_code = "calibrated_waiting_sync_frames"
        short_status = f"已标定 {rev} · 等待 {wait_what}"
        notice = (
            f"已加载第 {hist_count} 次标定版本 {rev}（{age_days:.1f} 天前{rms_text}），"
            f"等待 {wait_what} 恢复新鲜数据后立即输出真彩融合点云。"
        )

    return {
        "state": state,
        "rgb_lidar_fused": bool(has_live_colored_cloud),
        "revision": rev,
        "calibrated_at": record.get("published_at_utc"),
        "age_days": round(age_days, 2),
        "recalibration_interval_days": round(interval, 1),
        "recalibration_due": due,
        "history_count": hist_count,
        "previous_revision": record.get("previous_revision"),
        "intrinsics_source": cam_src,
        "extrinsics_source": f"calibrated:{rev}",
        "holdout_rms_mm": rms_mm,
        "reason_code": reason_code,
        "short_status": short_status,
        "notice": notice,
    }


def _coprime_pick(items: list[Any], limit: int) -> list[Any]:
    n = len(items)
    if n <= limit:
        return items
    step = max(1, int(round(n * 0.6180339887498949)))
    while math.gcd(step, n) != 1:
        step += 1
    return [items[(i * step) % n] for i in range(limit)]


def _distort_plumb_bob(xn: float, yn: float, d: Sequence[float]) -> tuple[float, float]:
    if not d or all(abs(c) < 1e-12 for c in d):
        return xn, yn
    k1 = float(d[0]) if len(d) > 0 else 0.0
    k2 = float(d[1]) if len(d) > 1 else 0.0
    p1 = float(d[2]) if len(d) > 2 else 0.0
    p2 = float(d[3]) if len(d) > 3 else 0.0
    k3 = float(d[4]) if len(d) > 4 else 0.0
    r2 = xn * xn + yn * yn
    if r2 > 9.0:
        return xn, yn
    radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
    xd = xn * radial + 2.0 * p1 * xn * yn + p2 * (r2 + 2.0 * xn * xn)
    yd = yn * radial + p1 * (r2 + 2.0 * yn * yn) + 2.0 * p2 * xn * yn
    return xd, yd


def project_calibrated_lidar_to_rgb(
    points_sensor_xyz: Iterable[tuple[float, float, float]],
    *,
    rgb_data: bytes | memoryview,
    img_width: int,
    img_height: int,
    img_step: int,
    img_encoding: str,
    intrinsics: dict[str, Any],
    extrinsic_cam_from_lidar: dict[str, Any],
    body_from_lidar_xyz: tuple[float, float, float] = (0.215, 0.0, 0.200),
    body_from_lidar_rpy: tuple[float, float, float] = (0.0, 0.6977, 0.0),
    depth_data: bytes | memoryview | None = None,
    depth_width: int = 0,
    depth_height: int = 0,
    depth_step: int = 0,
    depth_encoding: str = "",
    lidar_id: int = 0,
    max_points: int = 2400,
    min_depth_m: float = 0.15,
    max_depth_m: float = 12.0,
) -> dict[str, Any] | None:
    """Project raw sensor-frame LiDAR 3D points into live RGB pixels using active calibrated intrinsics & extrinsics.

    Returns the exact binary-encoded ``colored_lidar_cloud`` preview dictionary expected by
    ``console/server/cockpit_streams.py`` and ``console/web/cockpit.js``.
    """
    if img_width <= 0 or img_height <= 0 or img_step <= 0 or len(rgb_data) < img_height * img_step:
        return None
    enc = str(img_encoding).lower()
    if enc not in ("rgb8", "bgr8", "rgba8", "bgra8"):
        return None
    cam = normalize_camera_intrinsics(intrinsics)
    if cam is None:
        return None
    ext = normalize_extrinsic_transform(extrinsic_cam_from_lidar)
    r0, r1, r2 = ext["matrix_3x4"]

    # Scale intrinsics proportionally if calibration K was solved at a different resolution than the live stream
    cal_w = int(cam.get("width") or img_width)
    cal_h = int(cam.get("height") or img_height)
    sx = img_width / cal_w if cal_w > 0 else 1.0
    sy = img_height / cal_h if cal_h > 0 else 1.0
    fx = cam["fx"] * sx
    fy = cam["fy"] * sy
    cx = cam["cx"] * sx
    cy = cam["cy"] * sy
    dist = cam.get("d") or []

    # Precompute body_from_lidar rotation matrix (ZYX)
    roll, pitch, yaw = body_from_lidar_rpy
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cyw, syw = math.cos(yaw), math.sin(yaw)
    b00, b01, b02 = cyw * cp, cyw * sp * sr - syw * cr, cyw * sp * cr + syw * sr
    b10, b11, b12 = syw * cp, syw * sp * sr + cyw * cr, syw * sp * cr - cyw * sr
    b20, b21, b22 = -sp, cp * sr, cp * cr
    btx, bty, btz = body_from_lidar_xyz

    rgb_mv = memoryview(rgb_data)
    use_depth = (
        depth_data is not None
        and depth_width == img_width
        and depth_height == img_height
        and depth_step > 0
        and len(depth_data) >= depth_height * depth_step
        and str(depth_encoding).lower() in ("16uc1", "mono16", "32fc1")
    )
    depth_mv = memoryview(depth_data) if use_depth else None
    depth_is_u16 = str(depth_encoding).lower() in ("16uc1", "mono16")

    matched: list[tuple[float, float, float, int, int, int, int, int]] = []
    for px, py, pz in points_sensor_xyz:
        if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
            continue
        # Transform sensor -> camera optical frame (+Z forward, +X right, +Y down)
        xc = r0[0] * px + r0[1] * py + r0[2] * pz + r0[3]
        yc = r1[0] * px + r1[1] * py + r1[2] * pz + r1[3]
        zc = r2[0] * px + r2[1] * py + r2[2] * pz + r2[3]
        if not (min_depth_m <= zc <= max_depth_m):
            continue
        xd, yd = _distort_plumb_bob(xc / zc, yc / zc, dist)
        u = int(round(fx * xd + cx))
        v = int(round(fy * yd + cy))
        if not (0 <= u < img_width and 0 <= v < img_height):
            continue

        # Optional depth-consistency occlusion gate (reject background LiDAR points behind foreground RGB)
        if depth_mv is not None:
            if depth_is_u16:
                d_off = v * depth_step + u * 2
                if d_off + 2 <= len(depth_mv):
                    mm = struct.unpack_from("<H", depth_mv, d_off)[0]
                    if mm > 0:
                        img_z = mm * 0.001
                        if abs(zc - img_z) > 0.15 + 0.05 * img_z:
                            continue
            else:
                d_off = v * depth_step + u * 4
                if d_off + 4 <= len(depth_mv):
                    img_z = struct.unpack_from("<f", depth_mv, d_off)[0]
                    if math.isfinite(img_z) and img_z > 0.05 and abs(zc - img_z) > 0.15 + 0.05 * img_z:
                        continue

        # Read exact RGB pixel
        if enc == "rgb8":
            p = v * img_step + u * 3
            r_c, g_c, b_c = rgb_mv[p], rgb_mv[p + 1], rgb_mv[p + 2]
        elif enc == "bgr8":
            p = v * img_step + u * 3
            b_c, g_c, r_c = rgb_mv[p], rgb_mv[p + 1], rgb_mv[p + 2]
        elif enc == "rgba8":
            p = v * img_step + u * 4
            r_c, g_c, b_c = rgb_mv[p], rgb_mv[p + 1], rgb_mv[p + 2]
        else:
            p = v * img_step + u * 4
            b_c, g_c, r_c = rgb_mv[p], rgb_mv[p + 1], rgb_mv[p + 2]

        # Transform sensor -> body frame for 3D cockpit display
        bx = b00 * px + b01 * py + b02 * pz + btx
        by = b10 * px + b11 * py + b12 * pz + bty
        bz = b20 * px + b21 * py + b22 * pz + btz
        if not (abs(bx) <= 32.76 and abs(by) <= 32.76 and abs(bz) <= 32.76):
            continue
        matched.append((bx, by, bz, int(r_c), int(g_c), int(b_c), u, v))

    if not matched:
        return None

    selected = _coprime_pick(matched, max_points)
    n = len(selected)
    xyz_buf = bytearray(n * 6)
    rgb_buf = bytearray(n * 3)
    ids_buf = bytearray(n)
    uv_buf = bytearray(n * 4)
    lid = max(0, min(255, int(lidar_id)))
    for i, (bx, by, bz, r_c, g_c, b_c, u, v) in enumerate(selected):
        struct.pack_into(
            "<hhh",
            xyz_buf,
            i * 6,
            max(-32760, min(32760, int(round(bx * 1000.0)))),
            max(-32760, min(32760, int(round(by * 1000.0)))),
            max(-32760, min(32760, int(round(bz * 1000.0)))),
        )
        rgb_buf[i * 3] = r_c
        rgb_buf[i * 3 + 1] = g_c
        rgb_buf[i * 3 + 2] = b_c
        ids_buf[i] = lid
        struct.pack_into("<HH", uv_buf, i * 4, u, v)

    return {
        "count": n,
        "xyz_mm_b64": base64.b64encode(bytes(xyz_buf)).decode("ascii"),
        "rgb8_b64": base64.b64encode(bytes(rgb_buf)).decode("ascii"),
        "lidar_id_b64": base64.b64encode(bytes(ids_buf)).decode("ascii"),
        "pixel_uv_b64": base64.b64encode(bytes(uv_buf)).decode("ascii"),
        "depth_gated": use_depth,
        "intrinsics_source": cam["source"],
    }
