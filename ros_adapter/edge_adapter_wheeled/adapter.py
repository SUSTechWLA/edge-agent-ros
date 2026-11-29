"""LingAo differential wheeled chassis implementation of BaseRosControlAdapter.

Serves as the first reference embodiment adapter (`edge_adapter_wheeled`) for
NVIDIA Jetson Orin NX Super 16GB + LingAo 4WD differential chassis, running
identically across Gazebo simulation and attended hardware commissioning.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import time

from ros_adapter.contract import (
    ActuationCommand,
    BaseRosControlAdapter,
    SafeActuation,
    SafeHoldReceipt,
    StationaryProof,
    TelemetrySample,
    load_embodiment_manifest,
)


DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parents[1] / "manifests" / "lingao_orin_nx_wheeled.json"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _wrap_yaw(angle_rad: float) -> float:
    return math.atan2(math.sin(angle_rad), math.cos(angle_rad))


class LingAoWheeledAdapter(BaseRosControlAdapter):
    """Differential-drive kinematic clamp, perimeter guard, and ZERO_TWIST_LATCH supervisor."""

    def __init__(
        self,
        manifest: dict | None = None,
        *,
        operating_mode: str | None = None,
        verify_commissioned_profile: bool = True,
        repo_root: Path = REPO_ROOT,
    ):
        loaded = (
            load_embodiment_manifest(DEFAULT_MANIFEST_PATH, operating_mode=operating_mode)
            if manifest is None
            else (
                load_embodiment_manifest_dict(manifest, operating_mode=operating_mode)
            )
        )
        super().__init__(loaded)
        self.commissioned_control_sha256: str | None = None
        hw = self.manifest.get("hardware_platform") or {}
        rel_profile = hw.get("commissioned_control_profile")
        expected_sha = hw.get("commissioned_profile_sha256")
        if verify_commissioned_profile and rel_profile and expected_sha:
            profile_path = Path(rel_profile) if Path(rel_profile).is_absolute() else (repo_root / rel_profile)
            if profile_path.is_file():
                profile_obj = json.loads(profile_path.read_bytes())
                canonical = json.dumps(profile_obj, sort_keys=True, separators=(",", ":")).encode()
                digest = hashlib.sha256(canonical).hexdigest()
                if digest != expected_sha:
                    raise ValueError("lingao_commissioned_profile_sha256_mismatch")
                self.commissioned_control_sha256 = digest

    @classmethod
    def from_manifest_file(
        cls,
        path: str | Path = DEFAULT_MANIFEST_PATH,
        *,
        operating_mode: str | None = None,
        verify_commissioned_profile: bool = True,
    ) -> "LingAoWheeledAdapter":
        loaded = load_embodiment_manifest(path, operating_mode=operating_mode)
        return cls(
            loaded,
            operating_mode=loaded["active_operating_mode"],
            verify_commissioned_profile=verify_commissioned_profile,
        )

    def compute_safe_command(
        self,
        cmd: ActuationCommand,
        telemetry: TelemetrySample | None,
    ) -> SafeActuation:
        if not (
            math.isfinite(cmd.linear_x_mps)
            and math.isfinite(cmd.linear_y_mps)
            and math.isfinite(cmd.angular_z_radps)
        ):
            return SafeActuation(False, False, 0.0, 0.0, 0.0, 0.0, reason="non_finite_twist")

        limits = self.manifest["active_kinematic_limits"]
        max_fwd = float(limits["max_linear_x_mps"])
        max_rev = float(limits.get("max_reverse_x_mps", 0.0))
        max_yaw = float(limits["max_angular_z_radps"])

        # Differential base cannot execute lateral holonomic velocity.
        clamped = abs(cmd.linear_y_mps) > 1e-4 or abs(cmd.linear_z_mps) > 1e-4
        vx = cmd.linear_x_mps
        if vx > max_fwd:
            vx = max_fwd
            clamped = True
        elif vx < -max_rev:
            vx = -max_rev
            clamped = True

        wz = cmd.angular_z_radps
        if abs(wz) > max_yaw:
            wz = math.copysign(max_yaw, wz)
            clamped = True

        stop_dist = float(self.manifest["footprint"].get("emergency_stop_distance_m", 0.16))
        if (
            telemetry is not None
            and vx > 0.02
            and telemetry.min_perimeter_range_m is not None
            and math.isfinite(telemetry.min_perimeter_range_m)
            and telemetry.min_perimeter_range_m < stop_dist
        ):
            return SafeActuation(
                False,
                False,
                0.0,
                0.0,
                0.0,
                0.0,
                reason=f"perimeter_clearance_violation:{telemetry.min_perimeter_range_m:.3f}m",
            )

        return SafeActuation(
            admitted=True,
            clamped=clamped,
            linear_x_mps=round(vx, 6),
            linear_y_mps=0.0,
            linear_z_mps=0.0,
            angular_z_radps=round(wz, 6),
            reason="clamped_to_envelope" if clamped else "ok",
        )

    def execute_safe_hold(self, reason: str, *, latched: bool = False) -> SafeHoldReceipt:
        return SafeHoldReceipt(
            policy=self.manifest["safe_hold_policy"],
            reason=reason,
            epoch=self.fsm.epoch,
            boot_id=self.fsm.boot_id,
            latched=latched,
            stamp_monotonic_s=time.monotonic(),
        )

    def verify_stationary_or_hold(self, samples: list[TelemetrySample]) -> StationaryProof:
        wd = self.manifest["watchdog"]
        quiet_s = float(wd["stationary_seconds"])
        max_lin = float(wd.get("max_stationary_linear_mps", 0.025))
        max_ang = float(wd.get("max_stationary_angular_radps", 0.05))
        if len(samples) < 3:
            pose = (samples[-1].x_m, samples[-1].y_m, samples[-1].z_m, samples[-1].yaw_rad) if samples else (0.0, 0.0, 0.0, 0.0)
            return StationaryProof(False, len(samples), 0.0, math.inf, math.inf, pose)

        last = samples[-1]
        window: list[TelemetrySample] = [last]
        for item in reversed(samples[:-1]):
            window.append(item)
            span_mono = last.monotonic_s - item.monotonic_s
            span_ns = (last.stamp_ns - item.stamp_ns) * 1e-9
            if span_mono >= quiet_s and span_ns >= quiet_s * 0.9:
                break
        window.reverse()
        duration = max(0.0, window[-1].monotonic_s - window[0].monotonic_s)
        stamp_span = (window[-1].stamp_ns - window[0].stamp_ns) * 1e-9
        peak_v = max(abs(s.linear_speed_mps) for s in window)
        peak_w = max(abs(s.angular_speed_radps) for s in window)
        drift_xy = math.hypot(window[-1].x_m - window[0].x_m, window[-1].y_m - window[0].y_m)
        drift_yaw = abs(_wrap_yaw(window[-1].yaw_rad - window[0].yaw_rad))
        ok = (
            len(window) >= 3
            and duration >= quiet_s * 0.9
            and stamp_span >= quiet_s * 0.9
            and peak_v <= max_lin
            and peak_w <= max_ang
            and drift_xy <= max(0.02, max_lin * max(duration, 1.0))
            and drift_yaw <= max(0.05, max_ang * max(duration, 1.0))
        )
        return StationaryProof(
            verified=ok,
            sample_count=len(window),
            duration_s=round(duration, 3),
            max_linear_mps=round(peak_v, 5),
            max_angular_radps=round(peak_w, 5),
            pose_xyz_yaw=(
                round(last.x_m, 4),
                round(last.y_m, 4),
                round(last.z_m, 4),
                round(last.yaw_rad, 4),
            ),
        )


def load_embodiment_manifest_dict(manifest: dict, *, operating_mode: str | None = None) -> dict:
    from ros_adapter.contract import validate_embodiment_manifest

    raw = {k: v for k, v in manifest.items() if k not in ("active_operating_mode", "active_kinematic_limits", "manifest_sha256")}
    return validate_embodiment_manifest(raw, operating_mode=operating_mode)
