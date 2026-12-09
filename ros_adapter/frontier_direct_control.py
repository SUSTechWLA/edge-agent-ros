"""Frontier Model Direct Embodied Control Session & 20 Hz Safety Shield (SDD-070).

Bridges high-IQ, high-latency foundation models (Claude, GPT-Astra, Gemini Robotics,
DeepSeek) directly to heterogeneous robot embodiments (Wheeled, Quadruped, UAV,
Manipulator, Humanoid) without sacrificing 20 Hz physical collision/watchdog safety.

Key architectural mechanism — Move-Settle-Think Micro-Horizons:
  1. The slow cloud/VLA model (0.2–2 Hz) issues a bounded primitive:
     `BOUNDED_TWIST_PULSE`, `BODY_DELTA_POSE`, `MORPHOLOGY_ACTION`, or `HOLD_AND_FINISH`.
  2. Locally, `FrontierDirectControlSession` executes the primitive at `20 Hz` (50 ms)
     through a non-bypassable `SafetyShield` (telemetry freshness, dynamic obstacle
     perimeter veto, kinematic speed & acceleration clamping, E-stop latch).
  3. As soon as the pulse/delta completes, the session automatically settles into
     `SafeHold` (zero velocity / stand lock / hover hold) while waiting for the
     frontier model's next reasoning response — preventing both runaway blind
     coasting AND spurious chassis watchdog faults during multi-second LLM inference.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from typing import Any, Callable
from urllib.request import Request, urlopen
import uuid

from edge_contracts.frontier_brain import (
    DIRECT_CONTROL_COMMAND_SCHEMA,
    DirectControlCommand,
    DirectControlReceipt,
    validate_direct_control_command,
)
from .contract import (
    MORPHOLOGIES,
    SafeActuation,
    TelemetrySample,
    validate_embodiment_manifest,
)
from .safety_shield_native import create_native_shield


DIRECT_SYSTEM_PROMPT = (
    "You are a Frontier Embodied Robot Controller directly operating a physical robot under a 20 Hz SafetyShield. "
    "Given the goal, current pose, obstacle clearance, embodiment morphology, and last step receipt, output ONE "
    "JSON DirectControlCommand matching the schema:\n"
    "- Use BODY_DELTA_POSE (dx_m, dy_m, dyaw_deg, max_speed_mps) for accurate closed-loop micro-steps.\n"
    "- Use BOUNDED_TWIST_PULSE (linear_x_mps, linear_y_mps, angular_z_radps, duration_ms in [100,1500]) for smooth velocity pulses.\n"
    "- Use MORPHOLOGY_ACTION only for supported embodiment DOFs (e.g. body_height, gripper_width).\n"
    "- Use HOLD_AND_FINISH immediately once the goal is satisfied or if safe progress is impossible."
)


def _wrap_pi(angle_rad: float) -> float:
    return math.atan2(math.sin(angle_rad), math.cos(angle_rad))


@dataclass(frozen=True)
class ShieldDecision:
    admitted: bool
    veto_code: str
    actuation: SafeActuation
    stop_clearance_m: float


class SafetyShield:
    """20 Hz deterministic hardware safety envelope wrapping all direct model commands."""

    def __init__(
        self,
        manifest: dict[str, Any],
        *,
        max_telemetry_age_s: float = 0.50,
        reaction_time_s: float = 0.35,
        require_native: bool | None = None,
    ) -> None:
        mode = "frontier_direct_control" if "frontier_direct_control" in (manifest.get("operating_modes") or {}) else None
        self.manifest = validate_embodiment_manifest(manifest, operating_mode=mode)
        self.max_telemetry_age_s = float(max_telemetry_age_s)
        self.reaction_time_s = float(reaction_time_s)
        self.require_native = (
            os.environ.get("EDGE_REQUIRE_NATIVE_SHIELD") == "1"
            if require_native is None
            else bool(require_native)
        )
        fp = self.manifest["footprint"]
        self.radius_m = float(fp["radius_m"])
        self.estop_margin_m = float(fp.get("emergency_stop_distance_m", 0.16))
        self.limits = dict(self.manifest["active_kinematic_limits"])
        # Conservative cap for direct LLM control if manifest had no explicit frontier_direct_control mode
        if mode is None:
            self.limits["max_linear_x_mps"] = min(float(self.limits.get("max_linear_x_mps", 0.30)), 0.30)
            self.limits["max_angular_z_radps"] = min(float(self.limits.get("max_angular_z_radps", 0.60)), 0.60)

        self._prev_vx = 0.0
        self._prev_vy = 0.0
        self._prev_vz = 0.0
        self._prev_wz = 0.0
        self._native = create_native_shield(
            radius_m=self.radius_m,
            estop_margin_m=self.estop_margin_m,
            max_telemetry_age_s=self.max_telemetry_age_s,
            reaction_time_s=self.reaction_time_s,
            limits=self.limits,
        )
        if self._native is not None:
            self.engine = "cpp20_native"
        elif self.require_native:
            self.engine = "native_missing_fail_closed"
        else:
            self.engine = "python_fallback"

    def reset_slew(self) -> None:
        self._prev_vx = 0.0
        self._prev_vy = 0.0
        self._prev_vz = 0.0
        self._prev_wz = 0.0
        if self._native is not None:
            self._native.reset_slew()

    def evaluate_tick(
        self,
        *,
        desired_vx: float,
        desired_vy: float,
        desired_vz: float,
        desired_wz: float,
        telemetry: TelemetrySample | None,
        now_monotonic_s: float,
        dt_s: float = 0.05,
        estop_latched: bool = False,
        geofence_anchor_xy: tuple[float, float] | None = None,
        max_spatial_radius_m: float | None = None,
    ) -> ShieldDecision:
        if self._native is not None:
            res = self._native.evaluate_tick(
                desired_vx=desired_vx,
                desired_vy=desired_vy,
                desired_vz=desired_vz,
                desired_wz=desired_wz,
                telemetry=telemetry,
                now_monotonic_s=now_monotonic_s,
                dt_s=dt_s,
                estop_latched=estop_latched,
                geofence_anchor_xy=geofence_anchor_xy,
                max_spatial_radius_m=max_spatial_radius_m,
            )
            self._prev_vx = res["vx"] if res["admitted"] else 0.0
            self._prev_vy = res["vy"] if res["admitted"] else 0.0
            self._prev_vz = res["vz"] if res["admitted"] else 0.0
            self._prev_wz = res["wz"] if res["admitted"] else 0.0
            return ShieldDecision(
                admitted=res["admitted"],
                veto_code=res["veto_code"],
                actuation=SafeActuation(
                    res["admitted"],
                    res["clamped"],
                    res["vx"],
                    res["vy"],
                    res["vz"],
                    res["wz"],
                    res["reason"],
                ),
                stop_clearance_m=res["stop_clearance_m"],
            )
        if self.require_native:
            self.reset_slew()
            return ShieldDecision(
                admitted=False,
                veto_code="SHIELD_VETO_NATIVE_REQUIRED",
                actuation=SafeActuation(False, True, 0.0, 0.0, 0.0, 0.0, "native_safety_shield_unavailable"),
                stop_clearance_m=self.radius_m + self.estop_margin_m,
            )
        if estop_latched:
            self.reset_slew()
            return ShieldDecision(
                admitted=False,
                veto_code="SHIELD_VETO_ESTOP",
                actuation=SafeActuation(False, True, 0.0, 0.0, 0.0, 0.0, "estop_latched"),
                stop_clearance_m=self.radius_m + self.estop_margin_m,
            )

        if (
            telemetry is None
            or type(now_monotonic_s) not in (int, float)
            or not math.isfinite(float(now_monotonic_s))
            or type(telemetry.monotonic_s) not in (int, float)
            or not math.isfinite(float(telemetry.monotonic_s))
            or (float(now_monotonic_s) - float(telemetry.monotonic_s)) > self.max_telemetry_age_s
        ):
            self.reset_slew()
            return ShieldDecision(
                admitted=False,
                veto_code="SHIELD_VETO_STALE_TELEMETRY",
                actuation=SafeActuation(False, True, 0.0, 0.0, 0.0, 0.0, "stale_telemetry"),
                stop_clearance_m=self.radius_m + self.estop_margin_m,
            )

        # Hard sanity check against NaN/Inf or grossly unreasonable model/script commands
        for raw_v in (desired_vx, desired_vy, desired_vz, desired_wz):
            if type(raw_v) not in (int, float) or not math.isfinite(raw_v):
                self.reset_slew()
                return ShieldDecision(
                    admitted=False,
                    veto_code="SHIELD_VETO_UNREASONABLE_COMMAND",
                    actuation=SafeActuation(False, True, 0.0, 0.0, 0.0, 0.0, "nonfinite_command"),
                    stop_clearance_m=self.radius_m + self.estop_margin_m,
                )

        max_fwd = max(0.0, float(self.limits.get("max_linear_x_mps", 0.25)))
        max_rev = max(0.0, float(self.limits.get("max_reverse_x_mps", float(self.limits.get("max_linear_x_mps", 0.25)) * 0.5)))
        max_vy = max(0.0, float(self.limits.get("max_linear_y_mps", 0.0)))
        max_vz = max(0.0, float(self.limits.get("max_linear_z_mps", 0.0)))
        max_wz = max(0.0, float(self.limits.get("max_angular_z_radps", 0.50)))

        # Reject egregiously out-of-envelope commands (> 4x direct mode limit or > 3.0 m/s / 4.0 rad/s)
        # instead of silently executing a completely misunderstood unit/scale bug in generated scripts.
        if (
            abs(float(desired_vx)) > max(1.5, max_fwd * 5.0)
            or abs(float(desired_vy)) > max(1.2, max(0.25, max_vy) * 5.0)
            or abs(float(desired_wz)) > max(3.5, max_wz * 5.0)
        ):
            self.reset_slew()
            return ShieldDecision(
                admitted=False,
                veto_code="SHIELD_VETO_UNREASONABLE_COMMAND",
                actuation=SafeActuation(False, True, 0.0, 0.0, 0.0, 0.0, "command_exceeds_sanity_envelope"),
                stop_clearance_m=self.radius_m + self.estop_margin_m,
            )

        vx = max(-max_rev, min(max_fwd, float(desired_vx)))
        vy = max(-max_vy, min(max_vy, float(desired_vy)))
        vz = max(-max_vz, min(max_vz, float(desired_vz)))
        wz = max(-max_wz, min(max_wz, float(desired_wz)))
        clamped = (vx != desired_vx) or (vy != desired_vy) or (vz != desired_vz) or (wz != desired_wz)

        # Slew-rate (acceleration) limiting — exact ISO C++20 SafetyShieldCpp::evaluate_tick parity
        dt = max(0.005, float(dt_s) if type(dt_s) in (int, float) and math.isfinite(float(dt_s)) else 0.05)
        lin_acc = max(0.0, float(self.limits.get("max_linear_accel_mps2", 1.2))) * dt
        ang_acc = max(0.0, float(self.limits.get("max_angular_accel_radps2", 2.0))) * dt
        vx = max(self._prev_vx - lin_acc, min(self._prev_vx + lin_acc, vx))
        vy = max(self._prev_vy - lin_acc, min(self._prev_vy + lin_acc, vy))
        vz = max(self._prev_vz - lin_acc, min(self._prev_vz + lin_acc, vz))
        wz = max(self._prev_wz - ang_acc, min(self._prev_wz + ang_acc, wz))

        planar_speed = math.hypot(vx, vy)
        stop_clearance = self.radius_m + self.estop_margin_m + planar_speed * self.reaction_time_s
        if planar_speed > 1e-3:
            sectors = telemetry.sector_clearances_m or {}
            relevant_ranges: list[float] = []

            def _consider(val: Any) -> None:
                if type(val) in (int, float) and math.isfinite(float(val)):
                    relevant_ranges.append(float(val))

            if vx > 1e-3:
                _consider(sectors.get("front"))
            elif vx < -1e-3:
                _consider(sectors.get("rear"))
            if vy > 1e-3:
                _consider(sectors.get("left"))
            elif vy < -1e-3:
                _consider(sectors.get("right"))
            if not relevant_ranges:
                _consider(telemetry.min_perimeter_range_m)

            if relevant_ranges and min(relevant_ranges) < stop_clearance:
                self.reset_slew()
                return ShieldDecision(
                    admitted=False,
                    veto_code="SHIELD_VETO_OBSTACLE",
                    actuation=SafeActuation(False, True, 0.0, 0.0, 0.0, 0.0, "obstacle_within_directional_stop_envelope"),
                    stop_clearance_m=stop_clearance,
                )

        # Spatial tether geofence check: keep open-ended takeover strictly inside local radius
        if (
            planar_speed > 1e-3
            and geofence_anchor_xy is not None
            and max_spatial_radius_m is not None
            and type(max_spatial_radius_m) in (int, float)
            and math.isfinite(float(max_spatial_radius_m))
        ):
            ax, ay = geofence_anchor_xy
            if all(
                type(v) in (int, float) and math.isfinite(float(v))
                for v in (telemetry.x_m, telemetry.y_m, telemetry.yaw_rad, ax, ay)
            ):
                ax_f, ay_f = float(ax), float(ay)
                cur_dist = math.hypot(float(telemetry.x_m) - ax_f, float(telemetry.y_m) - ay_f)
                cy, sy = math.cos(float(telemetry.yaw_rad)), math.sin(float(telemetry.yaw_rad))
                pred_dt = max(dt, max(0.05, self.reaction_time_s))
                pred_x = float(telemetry.x_m) + (cy * vx - sy * vy) * pred_dt
                pred_y = float(telemetry.y_m) + (sy * vx + cy * vy) * pred_dt
                pred_dist = math.hypot(pred_x - ax_f, pred_y - ay_f)
                if pred_dist > float(max_spatial_radius_m) and pred_dist > cur_dist:
                    self.reset_slew()
                    return ShieldDecision(
                        admitted=False,
                        veto_code="SHIELD_VETO_GEOFENCE",
                        actuation=SafeActuation(False, True, 0.0, 0.0, 0.0, 0.0, "exceeded_takeover_geofence_radius"),
                        stop_clearance_m=stop_clearance,
                    )

        self._prev_vx, self._prev_vy, self._prev_vz, self._prev_wz = vx, vy, vz, wz
        return ShieldDecision(
            admitted=True,
            veto_code="OK",
            actuation=SafeActuation(True, clamped, vx, vy, vz, wz, "ok"),
            stop_clearance_m=stop_clearance,
        )


class FrontierDirectControlSession:
    """Manages leased micro-horizon direct control and SafeHold idle heartbeats."""

    def __init__(
        self,
        manifest: dict[str, Any],
        *,
        tick_hz: float = 20.0,
        max_telemetry_age_s: float = 0.50,
        max_spatial_radius_m: float | None = None,
        max_consecutive_vetoes: int = 3,
        require_native_shield: bool | None = None,
    ) -> None:
        if not 5.0 <= tick_hz <= 100.0:
            raise ValueError("invalid_tick_hz")
        self.tick_hz = float(tick_hz)
        self.dt_s = 1.0 / self.tick_hz
        self.shield = SafetyShield(
            manifest,
            max_telemetry_age_s=max_telemetry_age_s,
            require_native=require_native_shield,
        )
        self.manifest = self.shield.manifest
        self.morphology = self.manifest["morphology"]
        self.allowed_dofs = set(MORPHOLOGIES[self.morphology]["dof"])
        self.max_spatial_radius_m = max_spatial_radius_m
        self.max_consecutive_vetoes = max(1, int(max_consecutive_vetoes))
        self._geofence_anchor_xy: tuple[float, float] | None = None
        self._consecutive_vetoes: int = 0
        self._circuit_breaker_tripped: bool = False
        self._lease_id: str | None = None
        self._lease_actor: str | None = None
        self._estop_latched: bool = False
        self._morphology_state: dict[str, float] = {}

    @property
    def active_lease_id(self) -> str | None:
        return self._lease_id

    @property
    def circuit_breaker_tripped(self) -> bool:
        return self._circuit_breaker_tripped

    def reset_circuit_breaker(self) -> None:
        self._circuit_breaker_tripped = False
        self._consecutive_vetoes = 0
        self.shield.reset_slew()

    def set_geofence(self, anchor_xy: tuple[float, float], radius_m: float) -> None:
        self._geofence_anchor_xy = (float(anchor_xy[0]), float(anchor_xy[1]))
        self.max_spatial_radius_m = float(radius_m)

    def trigger_estop(self) -> None:
        self._estop_latched = True
        self.shield.reset_slew()

    def clear_estop(self) -> None:
        self._estop_latched = False
        self.shield.reset_slew()

    def acquire_lease(self, *, actor: str) -> str:
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("invalid_lease_actor")
        if self._estop_latched:
            raise RuntimeError("estop_latched")
        if self._lease_id is not None and self._lease_actor != actor:
            raise RuntimeError(f"lease_conflict:{self._lease_actor}")
        if self._lease_id is None:
            self._lease_id = f"direct-lease-{uuid.uuid4().hex[:16]}"
            self._lease_actor = actor.strip()
        return self._lease_id

    def release_lease(self, lease_id: str) -> None:
        if self._lease_id == lease_id:
            self._lease_id = None
            self._lease_actor = None
            self.shield.reset_slew()

    def idle_hold_tick(self) -> SafeActuation:
        """20 Hz zero-velocity heartbeat emitted while waiting for slow cloud LLM inference."""
        self.shield.reset_slew()
        return SafeActuation(True, False, 0.0, 0.0, 0.0, 0.0, f"safe_hold:{self.manifest['safe_hold_policy']}")

    def execute_primitive(
        self,
        command: DirectControlCommand | dict[str, Any],
        *,
        lease_id: str,
        operation_id: str,
        read_telemetry: Callable[[], TelemetrySample],
        apply_actuation: Callable[[SafeActuation], None],
        clock: Callable[[], float] | None = None,
    ) -> DirectControlReceipt:
        """Execute a single bounded primitive at 20 Hz and settle into SafeHold."""
        if self._circuit_breaker_tripped:
            apply_actuation(self.idle_hold_tick())
            return DirectControlReceipt(
                operation_id=operation_id,
                lease_id=lease_id,
                primitive=command["primitive"] if isinstance(command, dict) else command.primitive,
                outcome="CIRCUIT_BREAKER_TRIPPED",
                ticks_executed=0,
                settled_in_safe_hold=True,
                actual_dx_m=0.0,
                actual_dy_m=0.0,
                actual_dyaw_deg=0.0,
                min_clearance_observed_m=None,
                detail="Consecutive shield vetoes exceeded policy threshold; lease revoked.",
            )
        if self._lease_id is None or lease_id != self._lease_id:
            raise PermissionError("direct_control_lease_invalid")

        cmd = validate_direct_control_command(command) if isinstance(command, dict) else command
        start_sample = read_telemetry()
        if self._geofence_anchor_xy is None and self.max_spatial_radius_m is not None:
            self._geofence_anchor_xy = (start_sample.x_m, start_sample.y_m)
        now_fn = clock or (lambda: start_sample.monotonic_s)

        if cmd.primitive == "HOLD_AND_FINISH":
            apply_actuation(self.idle_hold_tick())
            return DirectControlReceipt(
                operation_id=operation_id,
                lease_id=lease_id,
                primitive=cmd.primitive,
                outcome="GOAL_COMPLETED",
                ticks_executed=1,
                settled_in_safe_hold=True,
                actual_dx_m=0.0,
                actual_dy_m=0.0,
                actual_dyaw_deg=0.0,
                min_clearance_observed_m=start_sample.min_perimeter_range_m,
                detail=cmd.reason,
            )

        if cmd.primitive == "MORPHOLOGY_ACTION":
            if cmd.morphology_dof not in self.allowed_dofs:
                apply_actuation(self.idle_hold_tick())
                return DirectControlReceipt(
                    operation_id=operation_id,
                    lease_id=lease_id,
                    primitive=cmd.primitive,
                    outcome="UNSUPPORTED_MORPHOLOGY_DOF",
                    ticks_executed=0,
                    settled_in_safe_hold=True,
                    actual_dx_m=0.0,
                    actual_dy_m=0.0,
                    actual_dyaw_deg=0.0,
                    min_clearance_observed_m=start_sample.min_perimeter_range_m,
                    detail=f"DOF '{cmd.morphology_dof}' not supported by {self.morphology}",
                )
            decision = self.shield.evaluate_tick(
                desired_vx=0.0,
                desired_vy=0.0,
                desired_vz=0.0,
                desired_wz=0.0,
                telemetry=start_sample,
                now_monotonic_s=now_fn(),
                dt_s=self.dt_s,
                estop_latched=self._estop_latched,
            )
            if not decision.admitted:
                apply_actuation(decision.actuation)
                return DirectControlReceipt(
                    operation_id=operation_id,
                    lease_id=lease_id,
                    primitive=cmd.primitive,
                    outcome=decision.veto_code,
                    ticks_executed=1,
                    settled_in_safe_hold=True,
                    actual_dx_m=0.0,
                    actual_dy_m=0.0,
                    actual_dyaw_deg=0.0,
                    min_clearance_observed_m=start_sample.min_perimeter_range_m,
                    detail=decision.actuation.reason,
                )
            self._morphology_state[cmd.morphology_dof] = cmd.morphology_target
            apply_actuation(self.idle_hold_tick())
            return DirectControlReceipt(
                operation_id=operation_id,
                lease_id=lease_id,
                primitive=cmd.primitive,
                outcome="COMPLETED_AND_SETTLED",
                ticks_executed=1,
                settled_in_safe_hold=True,
                actual_dx_m=0.0,
                actual_dy_m=0.0,
                actual_dyaw_deg=0.0,
                min_clearance_observed_m=start_sample.min_perimeter_range_m,
                detail=f"{cmd.morphology_dof}={cmd.morphology_target:.3f}",
            )

        x0, y0, yaw0 = start_sample.x_m, start_sample.y_m, start_sample.yaw_rad
        min_clear: float | None = start_sample.min_perimeter_range_m
        ticks = 0
        outcome = "COMPLETED_AND_SETTLED"
        detail = "ok"

        if cmd.primitive == "BOUNDED_TWIST_PULSE":
            max_ticks = max(1, round((cmd.duration_ms / 1000.0) * self.tick_hz))
            for _ in range(max_ticks):
                sample = read_telemetry()
                if sample.min_perimeter_range_m is not None:
                    min_clear = (
                        sample.min_perimeter_range_m
                        if min_clear is None
                        else min(min_clear, sample.min_perimeter_range_m)
                    )
                decision = self.shield.evaluate_tick(
                    desired_vx=cmd.linear_x_mps,
                    desired_vy=cmd.linear_y_mps,
                    desired_vz=cmd.linear_z_mps,
                    desired_wz=cmd.angular_z_radps,
                    telemetry=sample,
                    now_monotonic_s=now_fn(),
                    dt_s=self.dt_s,
                    estop_latched=self._estop_latched,
                    geofence_anchor_xy=self._geofence_anchor_xy,
                    max_spatial_radius_m=self.max_spatial_radius_m,
                )
                ticks += 1
                apply_actuation(decision.actuation)
                if not decision.admitted:
                    outcome = decision.veto_code
                    detail = decision.actuation.reason
                    break

        elif cmd.primitive == "BODY_DELTA_POSE":
            # Compute world target in odometry frame from initial body-local delta
            c0, s0 = math.cos(yaw0), math.sin(yaw0)
            target_x = x0 + c0 * cmd.dx_m - s0 * cmd.dy_m
            target_y = y0 + s0 * cmd.dx_m + c0 * cmd.dy_m
            target_yaw = _wrap_pi(yaw0 + math.radians(cmd.dyaw_deg))
            max_ticks = int(4.0 * self.tick_hz)

            for _ in range(max_ticks):
                sample = read_telemetry()
                if sample.min_perimeter_range_m is not None:
                    min_clear = (
                        sample.min_perimeter_range_m
                        if min_clear is None
                        else min(min_clear, sample.min_perimeter_range_m)
                    )
                err_world_x = target_x - sample.x_m
                err_world_y = target_y - sample.y_m
                cy, sy = math.cos(sample.yaw_rad), math.sin(sample.yaw_rad)
                err_bx = cy * err_world_x + sy * err_world_y
                err_by = -sy * err_world_x + cy * err_world_y
                dist_err = math.hypot(err_bx, err_by)
                yaw_err = _wrap_pi(target_yaw - sample.yaw_rad)

                if dist_err <= 0.025 and abs(math.degrees(yaw_err)) <= 2.5:
                    break

                if self.morphology == "wheeled_differential":
                    # Differential drive: align heading toward target if lateral offset exists, then finish yaw
                    if dist_err > 0.025:
                        heading_to_goal = math.atan2(err_world_y, err_world_x)
                        steer_err = _wrap_pi(heading_to_goal - sample.yaw_rad)
                        if abs(steer_err) > 0.45:
                            des_vx = 0.0
                            des_wz = 1.8 * steer_err
                        else:
                            des_vx = min(cmd.max_speed_mps, 1.5 * dist_err) * math.cos(steer_err)
                            des_wz = 1.6 * steer_err
                    else:
                        des_vx = 0.0
                        des_wz = 1.8 * yaw_err
                    des_vy = 0.0
                else:
                    # Omnidirectional legged / humanoid / UAV
                    des_vx = max(-cmd.max_speed_mps, min(cmd.max_speed_mps, 1.6 * err_bx))
                    des_vy = max(-cmd.max_speed_mps, min(cmd.max_speed_mps, 1.6 * err_by))
                    des_wz = 1.8 * yaw_err

                decision = self.shield.evaluate_tick(
                    desired_vx=des_vx,
                    desired_vy=des_vy,
                    desired_vz=0.0,
                    desired_wz=des_wz,
                    telemetry=sample,
                    now_monotonic_s=now_fn(),
                    dt_s=self.dt_s,
                    estop_latched=self._estop_latched,
                    geofence_anchor_xy=self._geofence_anchor_xy,
                    max_spatial_radius_m=self.max_spatial_radius_m,
                )
                ticks += 1
                apply_actuation(decision.actuation)
                if not decision.admitted:
                    outcome = decision.veto_code
                    detail = decision.actuation.reason
                    break

        # Mandatory post-primitive settle into SafeHold while waiting for next slow LLM turn
        apply_actuation(self.idle_hold_tick())
        if outcome.startswith("SHIELD_VETO"):
            self._consecutive_vetoes += 1
            if self._consecutive_vetoes >= self.max_consecutive_vetoes:
                self._circuit_breaker_tripped = True
                self._lease_id = None
                self._lease_actor = None
        else:
            self._consecutive_vetoes = 0
        end_sample = read_telemetry()
        c0, s0 = math.cos(yaw0), math.sin(yaw0)
        world_dx = end_sample.x_m - x0
        world_dy = end_sample.y_m - y0
        body_dx = c0 * world_dx + s0 * world_dy
        body_dy = -s0 * world_dx + c0 * world_dy
        body_dyaw_deg = math.degrees(_wrap_pi(end_sample.yaw_rad - yaw0))

        return DirectControlReceipt(
            operation_id=operation_id,
            lease_id=lease_id,
            primitive=cmd.primitive,
            outcome=outcome,
            ticks_executed=ticks,
            settled_in_safe_hold=True,
            actual_dx_m=body_dx,
            actual_dy_m=body_dy,
            actual_dyaw_deg=body_dyaw_deg,
            min_clearance_observed_m=min_clear,
            detail=detail,
        )

    def step_with_frontier_model(
        self,
        *,
        goal_text: str,
        observation_summary: dict[str, Any],
        last_receipt: DirectControlReceipt | None,
        lease_id: str,
        operation_id: str,
        model_url: str,
        frontier_model: str,
        read_telemetry: Callable[[], TelemetrySample],
        apply_actuation: Callable[[SafeActuation], None],
        clock: Callable[[], float] | None = None,
        transport: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
        timeout_s: float = 45.0,
    ) -> DirectControlReceipt:
        """Execute one closed-loop Sense -> Slow Frontier Model Think (in SafeHold) -> 20Hz Shielded Act step."""
        # Emit SafeHold heartbeat before starting potentially multi-second cloud inference
        apply_actuation(self.idle_hold_tick())
        sample = read_telemetry()

        user_context = {
            "goal": goal_text[:400],
            "embodiment": {
                "id": self.manifest["embodiment_id"],
                "morphology": self.morphology,
                "allowed_dofs": sorted(self.allowed_dofs),
                "kinematic_limits": self.shield.limits,
            },
            "telemetry": {
                "x_m": round(sample.x_m, 3),
                "y_m": round(sample.y_m, 3),
                "yaw_deg": round(math.degrees(sample.yaw_rad), 2),
                "min_perimeter_range_m": sample.min_perimeter_range_m,
            },
            "observation": observation_summary,
            "last_receipt": None if last_receipt is None else last_receipt.to_dict(),
        }

        payload = {
            "model": frontier_model,
            "stream": False,
            "format": DIRECT_CONTROL_COMMAND_SCHEMA,
            "options": {"temperature": 0, "num_predict": 512},
            "messages": [
                {"role": "system", "content": DIRECT_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(user_context, ensure_ascii=False)},
            ],
        }

        def _http_post(url: str, body: dict[str, Any], tout: float) -> dict[str, Any]:
            raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            req = Request(url.rstrip("/") + "/api/chat", data=raw, headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=tout) as resp:
                return json.loads(resp.read(262144).decode("utf-8"))

        call_fn = transport or _http_post
        reply = call_fn(model_url, payload, timeout_s)
        raw_cmd = json.loads(reply["message"]["content"])
        cmd = validate_direct_control_command(raw_cmd)
        return self.execute_primitive(
            cmd,
            lease_id=lease_id,
            operation_id=operation_id,
            read_telemetry=read_telemetry,
            apply_actuation=apply_actuation,
            clock=clock,
        )
