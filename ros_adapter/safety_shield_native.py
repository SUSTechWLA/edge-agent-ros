"""Pure-stdlib ctypes bridge to optional C++20 `libedge_safety_shield.so` (SDD-094).

When `libedge_safety_shield.so` (built from `src/edge_gateway`) is installed on Linux /
Jetson Orin NX, runs 20 Hz `SafetyShield` checks in native C++20 without Python GIL/GC
overhead. When absent or disabled (`EDGE_DISABLE_NATIVE_SHIELD=1`), returns None so
`ros_adapter/frontier_direct_control.py::SafetyShield` transparently uses its exact
pure-Python reference implementation.
"""
from __future__ import annotations

import ctypes
import math
import os
from pathlib import Path
from typing import Any

_LIB: ctypes.CDLL | None = None
_TRIED: bool = False

VETO_ENUM_TO_CODE_REASON: dict[int, tuple[str, str]] = {
    0: ("OK", "ok"),
    1: ("SHIELD_VETO_ESTOP", "estop_latched"),
    2: ("SHIELD_VETO_STALE_TELEMETRY", "stale_telemetry"),
    3: ("SHIELD_VETO_UNREASONABLE_COMMAND", "command_exceeds_sanity_envelope"),
    4: ("SHIELD_VETO_OBSTACLE", "obstacle_within_directional_stop_envelope"),
    5: ("SHIELD_VETO_GEOFENCE", "exceeded_takeover_geofence_radius"),
    6: ("SHIELD_VETO_WATCHDOG_SAFE_HOLD", "command_watchdog_safe_hold"),
}


class EdgeSafetyShieldConfig(ctypes.Structure):
    _fields_ = [
        ("radius_m", ctypes.c_double),
        ("estop_margin_m", ctypes.c_double),
        ("max_telemetry_age_s", ctypes.c_double),
        ("reaction_time_s", ctypes.c_double),
        ("max_linear_x_mps", ctypes.c_double),
        ("max_reverse_x_mps", ctypes.c_double),
        ("max_linear_y_mps", ctypes.c_double),
        ("max_linear_z_mps", ctypes.c_double),
        ("max_angular_z_radps", ctypes.c_double),
        ("max_linear_accel_mps2", ctypes.c_double),
        ("max_angular_accel_radps2", ctypes.c_double),
        ("command_timeout_s", ctypes.c_double),
    ]


class EdgeShieldTickInput(ctypes.Structure):
    _fields_ = [
        ("desired_vx", ctypes.c_double),
        ("desired_vy", ctypes.c_double),
        ("desired_vz", ctypes.c_double),
        ("desired_wz", ctypes.c_double),
        ("telemetry_valid", ctypes.c_int32),
        ("telemetry_monotonic_s", ctypes.c_double),
        ("x_m", ctypes.c_double),
        ("y_m", ctypes.c_double),
        ("yaw_rad", ctypes.c_double),
        ("sector_front_m", ctypes.c_double),
        ("sector_rear_m", ctypes.c_double),
        ("sector_left_m", ctypes.c_double),
        ("sector_right_m", ctypes.c_double),
        ("min_perimeter_range_m", ctypes.c_double),
        ("now_monotonic_s", ctypes.c_double),
        ("dt_s", ctypes.c_double),
        ("estop_latched", ctypes.c_int32),
        ("has_geofence", ctypes.c_int32),
        ("geofence_anchor_x", ctypes.c_double),
        ("geofence_anchor_y", ctypes.c_double),
        ("max_spatial_radius_m", ctypes.c_double),
    ]


class EdgeShieldTickOutput(ctypes.Structure):
    _fields_ = [
        ("admitted", ctypes.c_int32),
        ("clamped", ctypes.c_int32),
        ("veto_enum", ctypes.c_int32),
        ("vx", ctypes.c_double),
        ("vy", ctypes.c_double),
        ("vz", ctypes.c_double),
        ("wz", ctypes.c_double),
        ("stop_clearance_m", ctypes.c_double),
    ]


def _candidate_paths() -> list[str]:
    out: list[str] = []
    env_path = os.environ.get("EDGE_SAFETY_SHIELD_LIB", "").strip()
    if env_path:
        out.append(env_path)
    out.extend([
        "/opt/edge/install/edge_gateway/lib/libedge_safety_shield.so",
        "/opt/edge/install/lib/libedge_safety_shield.so",
        "/usr/local/lib/libedge_safety_shield.so",
    ])
    here = Path(__file__).resolve().parent.parent
    out.append(str(here / "build" / "libedge_safety_shield.so"))
    return out


def _configure_lib(lib: Any) -> Any:
    lib.edge_safety_shield_create.argtypes = [ctypes.POINTER(EdgeSafetyShieldConfig)]
    lib.edge_safety_shield_create.restype = ctypes.c_void_p
    lib.edge_safety_shield_destroy.argtypes = [ctypes.c_void_p]
    lib.edge_safety_shield_destroy.restype = None
    lib.edge_safety_shield_reset.argtypes = [ctypes.c_void_p]
    lib.edge_safety_shield_reset.restype = None
    lib.edge_safety_shield_evaluate_tick.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(EdgeShieldTickInput),
        ctypes.POINTER(EdgeShieldTickOutput),
    ]
    lib.edge_safety_shield_evaluate_tick.restype = ctypes.c_int32
    return lib


def _load_lib() -> Any | None:
    global _LIB, _TRIED
    if os.environ.get("EDGE_DISABLE_NATIVE_SHIELD") == "1":
        return None
    if _TRIED:
        return _LIB
    _TRIED = True
    for path in _candidate_paths():
        if not path or not os.path.isfile(path):
            continue
        try:
            _LIB = _configure_lib(ctypes.CDLL(path))
            return _LIB
        except (OSError, AttributeError):
            continue
    return None


def reset_native_shield_loader() -> None:
    """Allow unit tests to reset cached library handle after changing env/mocks."""
    global _LIB, _TRIED
    _LIB = None
    _TRIED = False


def native_shield_available() -> bool:
    return _load_lib() is not None


class NativeSafetyShieldHandle:
    """RAII wrapper around a C++20 `SafetyShieldCpp` instance from `libedge_safety_shield.so`."""

    def __init__(self, lib: Any, cfg: EdgeSafetyShieldConfig) -> None:
        self._lib = lib
        self._handle = lib.edge_safety_shield_create(ctypes.byref(cfg))
        if not self._handle:
            raise RuntimeError("edge_safety_shield_create returned NULL")

    def reset_slew(self) -> None:
        if self._handle:
            self._lib.edge_safety_shield_reset(self._handle)

    def evaluate_tick(
        self,
        *,
        desired_vx: float,
        desired_vy: float,
        desired_vz: float,
        desired_wz: float,
        telemetry: Any | None,
        now_monotonic_s: float,
        dt_s: float = 0.05,
        estop_latched: bool = False,
        geofence_anchor_xy: tuple[float, float] | None = None,
        max_spatial_radius_m: float | None = None,
    ) -> dict[str, Any]:
        nan = float("nan")
        sectors = (getattr(telemetry, "sector_clearances_m", None) or {}) if telemetry is not None else {}
        min_perim = getattr(telemetry, "min_perimeter_range_m", None) if telemetry is not None else None
        def _num_or_nan(val: Any) -> float:
            if type(val) in (int, float):
                return float(val)
            return nan

        inp = EdgeShieldTickInput(
            desired_vx=_num_or_nan(desired_vx),
            desired_vy=_num_or_nan(desired_vy),
            desired_vz=_num_or_nan(desired_vz),
            desired_wz=_num_or_nan(desired_wz),
            telemetry_valid=1 if telemetry is not None else 0,
            telemetry_monotonic_s=_num_or_nan(telemetry.monotonic_s) if telemetry is not None else 0.0,
            x_m=_num_or_nan(telemetry.x_m) if telemetry is not None else 0.0,
            y_m=_num_or_nan(telemetry.y_m) if telemetry is not None else 0.0,
            yaw_rad=_num_or_nan(telemetry.yaw_rad) if telemetry is not None else 0.0,
            sector_front_m=_num_or_nan(sectors.get("front")),
            sector_rear_m=_num_or_nan(sectors.get("rear")),
            sector_left_m=_num_or_nan(sectors.get("left")),
            sector_right_m=_num_or_nan(sectors.get("right")),
            min_perimeter_range_m=_num_or_nan(min_perim),
            now_monotonic_s=_num_or_nan(now_monotonic_s),
            dt_s=_num_or_nan(dt_s),
            estop_latched=1 if estop_latched else 0,
            has_geofence=1 if (geofence_anchor_xy is not None and max_spatial_radius_m is not None) else 0,
            geofence_anchor_x=_num_or_nan(geofence_anchor_xy[0]) if geofence_anchor_xy is not None else 0.0,
            geofence_anchor_y=_num_or_nan(geofence_anchor_xy[1]) if geofence_anchor_xy is not None else 0.0,
            max_spatial_radius_m=_num_or_nan(max_spatial_radius_m) if max_spatial_radius_m is not None else 0.0,
        )
        out = EdgeShieldTickOutput()
        rc = self._lib.edge_safety_shield_evaluate_tick(self._handle, ctypes.byref(inp), ctypes.byref(out))
        if rc != 0:
            raise RuntimeError(f"edge_safety_shield_evaluate_tick failed: rc={rc}")
        code, reason = VETO_ENUM_TO_CODE_REASON.get(int(out.veto_enum), ("SHIELD_VETO_UNKNOWN", "unknown"))
        if int(out.veto_enum) == 3 and not all(
            type(v) in (int, float) and math.isfinite(float(v))
            for v in (desired_vx, desired_vy, desired_vz, desired_wz)
        ):
            reason = "nonfinite_command"
        return {
            "admitted": bool(out.admitted),
            "clamped": bool(out.clamped),
            "veto_code": code,
            "reason": reason,
            "vx": float(out.vx),
            "vy": float(out.vy),
            "vz": float(out.vz),
            "wz": float(out.wz),
            "stop_clearance_m": float(out.stop_clearance_m),
        }

    def close(self) -> None:
        if self._handle:
            self._lib.edge_safety_shield_destroy(self._handle)
            self._handle = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def create_native_shield(
    *,
    radius_m: float,
    estop_margin_m: float,
    max_telemetry_age_s: float,
    reaction_time_s: float,
    limits: dict[str, Any],
    command_timeout_s: float = 0.50,
) -> NativeSafetyShieldHandle | None:
    lib = _load_lib()
    if lib is None:
        return None
    max_fwd = float(limits.get("max_linear_x_mps", 0.25))
    cfg = EdgeSafetyShieldConfig(
        radius_m=float(radius_m),
        estop_margin_m=float(estop_margin_m),
        max_telemetry_age_s=float(max_telemetry_age_s),
        reaction_time_s=float(reaction_time_s),
        max_linear_x_mps=max_fwd,
        max_reverse_x_mps=float(limits.get("max_reverse_x_mps", max_fwd * 0.5)),
        max_linear_y_mps=float(limits.get("max_linear_y_mps", 0.0)),
        max_linear_z_mps=float(limits.get("max_linear_z_mps", 0.0)),
        max_angular_z_radps=float(limits.get("max_angular_z_radps", 0.50)),
        max_linear_accel_mps2=float(limits.get("max_linear_accel_mps2", 1.2)),
        max_angular_accel_radps2=float(limits.get("max_angular_accel_radps2", 2.0)),
        command_timeout_s=float(command_timeout_s),
    )
    return NativeSafetyShieldHandle(lib, cfg)
