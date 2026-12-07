"""Deficit classification and single-action Chinese operator prompts for board calibration.

Pure geometric evaluation (stdlib + math only; zero rclpy imports).
"""
from __future__ import annotations

import math

from calibration import view_coverage


def _plane_angles_deg(plane):
    """Extract (pitch_deg, yaw_deg) of a measured target plane in camera optical axes.

    Returns (None, None) when metric plane normal is unavailable or non-finite.
    """
    if not isinstance(plane, dict):
        return None, None
    normal = plane.get("normal")
    if (not isinstance(normal, list) or len(normal) != 3
            or not all(type(v) in (int, float) and math.isfinite(v) for v in normal)):
        return None, None
    nx, ny, nz = float(normal[0]), float(normal[1]), float(normal[2])
    norm = math.hypot(nx, ny, nz)
    if not 0.95 <= norm <= 1.05 or abs(nz) < 1e-4:
        return None, None
    sign = -1.0 if nz < 0 else 1.0
    nx, ny, nz = sign * nx / norm, sign * ny / norm, sign * nz / norm
    pitch_deg = round(math.degrees(math.atan2(ny, nz)), 1)
    yaw_deg = round(math.degrees(math.atan2(nx, nz)), 1)
    return pitch_deg, yaw_deg


def analyze_extrinsic_deficit(
    prior_observations,
    current_plane=None,
    *,
    min_fit=3,
    min_holdout=2,
    minimum_lateral_m=None,
    solver_rejected=False,
):
    """Identify the single next missing board angle/baseline when robot viewpoints are exhausted.

    Numeric angle degrees are included in the instruction ONLY when metric plane geometry
    is actually measured (``measurable is True``).
    """
    obs_list = list(prior_observations or [])
    required = int(min_fit) + int(min_holdout)
    pitches, yaws = [], []
    for item in obs_list:
        cam = item.get("camera") if isinstance(item, dict) else None
        p_deg, y_deg = _plane_angles_deg(cam)
        if p_deg is not None and y_deg is not None:
            pitches.append(p_deg)
            yaws.append(y_deg)

    cur_pitch, cur_yaw = _plane_angles_deg(current_plane)
    measurable = cur_pitch is not None or bool(pitches)
    cov = view_coverage.coverage(obs_list) if obs_list else {"left_m": 0.0, "right_m": 0.0, "cells": []}

    missing_right = (minimum_lateral_m is not None and cov["right_m"] < minimum_lateral_m)
    missing_left = (minimum_lateral_m is not None and cov["left_m"] < minimum_lateral_m)

    if missing_right and len(obs_list) < required:
        code = "yaw_right_toward_robot"
        target_deg = 15.0 if measurable else None
        angle_clause = f"将板右侧边缘向车头方向偏转约 {int(target_deg)}°" if measurable else "将板右侧边缘向车头方向适度偏转"
        ref_dir = "板右侧边缘朝车头方向"
    elif missing_left and len(obs_list) < required:
        code = "yaw_left_toward_robot"
        target_deg = 15.0 if measurable else None
        angle_clause = f"将板左侧边缘向车头方向偏转约 {int(target_deg)}°" if measurable else "将板左侧边缘向车头方向适度偏转"
        ref_dir = "板左侧边缘朝车头方向"
    elif not pitches or min(pitches) > -10.0:
        code = "pitch_toward_robot"
        target_deg = 15.0 if measurable else None
        angle_clause = f"将板上边缘向车头方向倾斜约 {int(target_deg)}°" if measurable else "将板上边缘向车头方向适度倾斜"
        ref_dir = "板上边缘朝车头方向"
    elif max(pitches) < 10.0:
        code = "pitch_away_from_robot"
        target_deg = 15.0 if measurable else None
        angle_clause = f"将板上边缘向远离车头方向倾斜约 {int(target_deg)}°" if measurable else "将板上边缘向远离车头方向适度倾斜"
        ref_dir = "板上边缘朝远离车头方向"
    elif not yaws or min(yaws) > -10.0:
        code = "yaw_left_toward_robot"
        target_deg = 15.0 if measurable else None
        angle_clause = f"将板左侧边缘向车头方向偏转约 {int(target_deg)}°" if measurable else "将板左侧边缘向车头方向适度偏转"
        ref_dir = "板左侧边缘朝车头方向"
    else:
        code = "yaw_right_toward_robot"
        target_deg = 15.0 if measurable else None
        angle_clause = f"将板右侧边缘向车头方向偏转约 {int(target_deg)}°" if measurable else "将板右侧边缘向车头方向适度偏转"
        ref_dir = "板右侧边缘朝车头方向"

    instruction = (
        f"车辆已停稳并锁止。请站在板侧，{angle_clause}，"
        "保持四个角码和四个孔可见；听到或看到采样完成提示后再松手。"
    )
    payload = {
        "code": code,
        "reference_direction": ref_dir,
        "hold_condition": "四个角码和四个孔同时可见并保持静止直至采样完成提示",
        "measurable": measurable,
        "accepted_poses": len(obs_list),
        "required_poses": required,
        "solver_rejected": bool(solver_rejected),
        "instruction": instruction,
    }
    if measurable:
        payload["target_tilt_deg"] = target_deg
        if cur_pitch is not None and cur_yaw is not None:
            payload["current_tilt_deg"] = [cur_pitch, cur_yaw]
        if pitches:
            payload["captured_pitch_range_deg"] = [round(min(pitches), 1), round(max(pitches), 1)]
        if yaws:
            payload["captured_yaw_range_deg"] = [round(min(yaws), 1), round(max(yaws), 1)]
    return payload


def camera_tilt_instruction(aim, *, measurable=True, current_tilt_deg=None):
    """Build a single-action Chinese operator instruction for joint/intrinsic board tilt."""
    specs = {
        "bottom": ("板上边缘朝远离车头方向，降低板高使下排角码进入画面底部", None,
                   "将板上边缘向远离车头方向倾斜并适度下移，使下排角码进入画面底部"),
        "pitch_down": ("板上边缘朝车头方向", 20, "将板上边缘向车头方向倾斜"),
        "pitch_up": ("板上边缘朝远离车头方向", 20, "将板上边缘向远离车头方向倾斜"),
        "roll_left": ("从车头看向标定板时左上角压低", 15, "将板左上角向下倾斜"),
        "roll_right": ("从车头看向标定板时右上角压低", 15, "将板右上角向下倾斜"),
        "spread": ("板侧边缘朝车头斜向偏转", 15, "将板侧边缘向车头方向斜向偏转"),
        "holdout": ("换一个未使用的板面倾角并保持前雷达可见四孔", 15, "将板上边缘或侧边缘改变一个新倾角"),
        "common": ("板面正对车头进入相机与前雷达共同视野", None, "将板面正对车头放入共同视野"),
    }
    ref_dir, deg, action = specs.get(aim, specs["spread"])
    if measurable and deg is not None:
        action = f"{action}约 {deg}°"
    joint_clause = "保持四个角码和四个孔可见" if aim in ("common", "holdout", "bottom") else "保持四个角码完整可见"
    text = f"车辆已停稳并锁止。请站在板侧，{action}，{joint_clause}；听到或看到采样完成提示后再松手。"
    result = {
        "code": aim,
        "reference_direction": ref_dir,
        "hold_condition": f"{joint_clause}并保持静止直至采样完成提示",
        "measurable": bool(measurable and deg is not None),
        "instruction": text,
    }
    if measurable and deg is not None:
        result["target_tilt_deg"] = float(deg)
    if current_tilt_deg is not None and measurable:
        result["current_tilt_deg"] = list(current_tilt_deg)
    return result
