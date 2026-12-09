"""Standardized heterogeneous ROS Control Adapter contract and SafeHold state machine.

This module isolates hardware-specific locomotion tracking, kinematic clamping,
and fail-safe hold policies from Edge Agent's cognitive planning and mission
ledger layers (SDD-067).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import math
from pathlib import Path
import re
import time
import uuid

from edge_contracts.semantic_costmap import LOCOMOTION_PROFILES


ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,95}")
BOOT_RE = re.compile(r"[0-9a-f]{32}")
TOPIC_RE = re.compile(r"/[A-Za-z0-9_./]{1,120}")

MORPHOLOGIES = {
    "wheeled_differential": {
        "dof": ("vx", "wz"),
        "default_safe_hold": "ZERO_TWIST_LATCH",
        "description": "差速轮式底盘（平面二维线速度与偏航角速度控制，支持原地转向）",
    },
    "wheeled_ackermann": {
        "dof": ("vx", "steering_angle"),
        "default_safe_hold": "ZERO_TWIST_LATCH",
        "description": "阿克曼前轮转向轮式底盘（受最小转弯半径约束，禁止原地旋转）",
    },
    "quadruped_legged": {
        "dof": ("vx", "vy", "wz", "body_height", "gait"),
        "default_safe_hold": "STAND_LOCK",
        "description": "四足机器人（全向速度、机身高度与步态切换控制）",
    },
    "uav_multirotor": {
        "dof": ("vx", "vy", "vz", "wz", "altitude_hold"),
        "default_safe_hold": "HOVER_HOLD",
        "description": "多旋翼无人机（三维速度/位置轨迹跟踪与定点悬停保持）",
    },
    "manipulator_arm": {
        "dof": ("ee_pose_6d", "joint_positions", "gripper_width"),
        "default_safe_hold": "JOINT_BRAKE_HOLD",
        "description": "多自由度机械臂与末端夹爪（关节阻抗/抱闸与碰撞球包络保护）",
    },
    "humanoid_loco_manipulation": {
        "dof": ("pelvis_vx", "pelvis_vy", "pelvis_wz", "upper_body_joints"),
        "default_safe_hold": "ZMP_DOUBLE_SUPPORT",
        "description": "双足人形机器人（全身运动控制 WBC 与双足支撑静平衡保持）",
    },
}

SAFE_HOLD_POLICIES = {
    "ZERO_TWIST_LATCH",
    "STAND_LOCK",
    "HOVER_HOLD",
    "JOINT_BRAKE_HOLD",
    "ZMP_DOUBLE_SUPPORT",
}


class SafeHoldState(str, Enum):
    DISARMED = "DISARMED"
    QUIET = "QUIET"
    READY = "READY"
    LEASE_HELD = "LEASE_HELD"
    SAFE_HOLD = "SAFE_HOLD"
    ESTOP_LATCHED = "ESTOP_LATCHED"


def _finite(val) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def canonical_sha256(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def validate_embodiment_manifest(manifest: dict, *, operating_mode: str | None = None) -> dict:
    """Validate an EmbodimentManifest v1 dictionary and resolve active operating mode limits."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("invalid_embodiment_schema_version")
    required = {
        "schema_version",
        "embodiment_id",
        "label",
        "morphology",
        "hardware_platform",
        "safe_hold_policy",
        "locomotion_profile",
        "footprint",
        "kinematic_limits",
        "watchdog",
        "ros_endpoints",
    }
    missing = required - set(manifest)
    if missing:
        raise ValueError(f"missing_embodiment_fields:{','.join(sorted(missing))}")
    if not isinstance(manifest["embodiment_id"], str) or not ID_RE.fullmatch(manifest["embodiment_id"]):
        raise ValueError("invalid_embodiment_id")
    if not isinstance(manifest["label"], str) or not 1 <= len(manifest["label"].strip()) <= 96:
        raise ValueError("invalid_embodiment_label")
    morphology = manifest["morphology"]
    if morphology not in MORPHOLOGIES:
        raise ValueError(f"unsupported_morphology:{morphology}")
    if manifest["safe_hold_policy"] not in SAFE_HOLD_POLICIES:
        raise ValueError(f"unsupported_safe_hold_policy:{manifest['safe_hold_policy']}")
    loc_prof = manifest["locomotion_profile"]
    if loc_prof not in LOCOMOTION_PROFILES and loc_prof not in ("aerial_3d", "fixed_base_arm", "biped_humanoid"):
        raise ValueError(f"unsupported_locomotion_profile:{loc_prof}")

    fp = manifest["footprint"]
    if (
        not isinstance(fp, dict)
        or not _finite(fp.get("radius_m"))
        or not 0.05 <= float(fp["radius_m"]) <= 5.0
        or not _finite(fp.get("ground_clearance_m"))
        or not 0.0 <= float(fp["ground_clearance_m"]) <= 50.0
    ):
        raise ValueError("invalid_embodiment_footprint")

    wd = manifest["watchdog"]
    if (
        not isinstance(wd, dict)
        or type(wd.get("command_timeout_ms")) is not int
        or not 40 <= wd["command_timeout_ms"] <= 2000
        or not _finite(wd.get("stationary_seconds"))
        or not 0.1 <= float(wd["stationary_seconds"]) <= 10.0
    ):
        raise ValueError("invalid_embodiment_watchdog")

    endpoints = manifest["ros_endpoints"]
    if not isinstance(endpoints, dict) or not {"command", "safe_command", "odometry", "stop", "status"} <= set(endpoints):
        raise ValueError("invalid_embodiment_ros_endpoints")
    for name, topic in endpoints.items():
        if not isinstance(topic, str) or not TOPIC_RE.fullmatch(topic):
            raise ValueError(f"invalid_ros_endpoint_topic:{name}")

    base_limits = dict(manifest["kinematic_limits"])
    if not isinstance(base_limits, dict) or not base_limits:
        raise ValueError("invalid_kinematic_limits")
    for key, val in base_limits.items():
        if not _finite(val) or float(val) < 0.0:
            raise ValueError(f"invalid_kinematic_limit:{key}")

    modes = manifest.get("operating_modes") or {}
    selected_mode = operating_mode or manifest.get("default_operating_mode") or "default"
    if modes and selected_mode in modes:
        mode_spec = modes[selected_mode]
        if not isinstance(mode_spec, dict):
            raise ValueError("invalid_operating_mode_spec")
        for key, val in (mode_spec.get("kinematic_limits") or {}).items():
            if not _finite(val) or float(val) < 0.0:
                raise ValueError(f"invalid_mode_kinematic_limit:{key}")
            base_limits[key] = float(val)
    elif operating_mode is not None and operating_mode != "default":
        raise ValueError(f"unknown_operating_mode:{operating_mode}")

    kc = manifest.get("kinematics_constraints")
    if kc is not None:
        if not isinstance(kc, dict):
            raise ValueError("invalid_kinematics_constraints")
        for num_k in ("wheelbase_m", "track_m", "min_turning_radius_m", "max_steering_angle_rad", "goal_yaw_tolerance_rad"):
            if num_k in kc and (not _finite(kc[num_k]) or float(kc[num_k]) < 0.0):
                raise ValueError(f"invalid_kinematics_constraint:{num_k}")
        for bool_k in ("can_rotate_in_place", "allow_reverse", "require_goal_yaw"):
            if bool_k in kc and not isinstance(kc[bool_k], bool):
                raise ValueError(f"invalid_kinematics_constraint:{bool_k}")
        if morphology == "wheeled_ackermann":
            if kc.get("can_rotate_in_place") is not False:
                raise ValueError("ackermann_cannot_rotate_in_place")
            if not _finite(kc.get("min_turning_radius_m")) or float(kc["min_turning_radius_m"]) <= 0.05:
                raise ValueError("ackermann_requires_min_turning_radius")

    normalized = dict(manifest)
    normalized["active_operating_mode"] = selected_mode
    normalized["active_kinematic_limits"] = base_limits
    normalized["manifest_sha256"] = canonical_sha256(manifest)
    return normalized


def load_embodiment_manifest(path: str | Path, *, operating_mode: str | None = None) -> dict:
    raw = json.loads(Path(path).read_bytes())
    return validate_embodiment_manifest(raw, operating_mode=operating_mode)


@dataclass(frozen=True)
class ActuationCommand:
    linear_x_mps: float = 0.0
    linear_y_mps: float = 0.0
    linear_z_mps: float = 0.0
    angular_z_radps: float = 0.0
    joint_targets: tuple[float, ...] = ()
    owner: str = "edge_gateway"
    stamp_monotonic_s: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class SafeActuation:
    admitted: bool
    clamped: bool
    linear_x_mps: float
    linear_y_mps: float
    linear_z_mps: float
    angular_z_radps: float
    reason: str = "ok"


@dataclass(frozen=True)
class TelemetrySample:
    stamp_ns: int
    monotonic_s: float
    x_m: float
    y_m: float
    z_m: float
    yaw_rad: float
    linear_speed_mps: float
    angular_speed_radps: float
    frame_id: str = "odom"
    child_frame_id: str = "base_link"
    min_perimeter_range_m: float | None = None
    sector_clearances_m: dict[str, float] | None = None


@dataclass(frozen=True)
class SafeHoldReceipt:
    policy: str
    reason: str
    epoch: int
    boot_id: str
    latched: bool
    stamp_monotonic_s: float


@dataclass(frozen=True)
class StationaryProof:
    verified: bool
    sample_count: int
    duration_s: float
    max_linear_mps: float
    max_angular_radps: float
    pose_xyz_yaw: tuple[float, float, float, float]


class BodyAuthorityWire:
    """Encoder/decoder for Edge Gateway's BodyAuthority v1 protocol."""

    @staticmethod
    def encode_state(boot_id: str, epoch: int, phase: str, owner: str = "-") -> str:
        if not BOOT_RE.fullmatch(boot_id) or epoch <= 0 or phase not in ("quiet", "ready", "held"):
            raise ValueError("invalid_body_authority_state")
        wire_owner = owner if phase == "held" else "-"
        if phase == "held" and (not wire_owner or wire_owner == "-" or " " in wire_owner):
            raise ValueError("invalid_body_authority_owner")
        return f"v1 {boot_id} {epoch} {phase} {wire_owner}"

    @staticmethod
    def parse_command(wire: str) -> dict:
        if not isinstance(wire, str) or len(wire) > 512:
            raise ValueError("invalid_body_command_length")
        parts = wire.strip().split()
        if len(parts) < 5 or parts[0] != "v1" or not BOOT_RE.fullmatch(parts[1]) or not parts[2].isdigit():
            raise ValueError("invalid_body_command_header")
        epoch = int(parts[2])
        owner = parts[3]
        verb = parts[4]
        if epoch <= 0 or not owner or owner == "-":
            raise ValueError("invalid_body_command_grant")
        if verb in ("open", "stop") and len(parts) == 5:
            return {"boot": parts[1], "epoch": epoch, "owner": owner, "verb": verb}
        if verb == "drive" and len(parts) == 8 and parts[5].isdigit():
            seq = int(parts[5])
            vx = float(parts[6])
            wz = float(parts[7])
            if seq <= 0 or not (_finite(vx) and _finite(wz)):
                raise ValueError("invalid_body_drive_values")
            return {
                "boot": parts[1],
                "epoch": epoch,
                "owner": owner,
                "verb": "drive",
                "seq": seq,
                "linear_x_mps": vx,
                "angular_z_radps": wz,
            }
        raise ValueError("invalid_body_command_verb")


class SafeHoldStateMachine:
    """Deterministic lease & fail-safe state machine shared across all robot morphologies."""

    def __init__(self, *, command_timeout_ms: int = 250, boot_id: str | None = None):
        self.boot_id = boot_id or uuid.uuid4().hex
        if not BOOT_RE.fullmatch(self.boot_id):
            raise ValueError("boot_id must be 32 lowercase hex chars")
        self.command_timeout_s = command_timeout_ms / 1000.0
        self.epoch = 1
        self.state = SafeHoldState.QUIET
        self.owner = "-"
        self.last_seq = 0
        self.last_command_s = 0.0
        self.watchdog_trips = 0
        self.estop_trips = 0

    def arm_ready(self) -> None:
        if self.state == SafeHoldState.ESTOP_LATCHED:
            raise RuntimeError("cannot_arm_while_estop_latched")
        if self.state in (SafeHoldState.DISARMED, SafeHoldState.QUIET, SafeHoldState.SAFE_HOLD):
            if self.state == SafeHoldState.SAFE_HOLD:
                self.epoch += 1
            self.owner = "-"
            self.last_seq = 0
            self.state = SafeHoldState.READY

    def acquire_or_refresh_lease(self, owner: str, now_s: float) -> None:
        if self.state == SafeHoldState.ESTOP_LATCHED:
            raise RuntimeError("estop_latched")
        if self.state in (SafeHoldState.QUIET, SafeHoldState.SAFE_HOLD):
            self.arm_ready()
        if self.state == SafeHoldState.READY:
            self.state = SafeHoldState.LEASE_HELD
            self.owner = owner
            self.last_seq = 0
            self.last_command_s = now_s
            return
        if self.state == SafeHoldState.LEASE_HELD:
            if self.owner != owner:
                raise RuntimeError(f"lease_held_by_other_owner:{self.owner}")
            self.last_command_s = now_s

    def release_lease(self, owner: str | None = None) -> None:
        if self.state == SafeHoldState.ESTOP_LATCHED:
            return
        if self.state == SafeHoldState.LEASE_HELD and (owner is None or owner == self.owner):
            self.epoch += 1
            self.owner = "-"
            self.last_seq = 0
            self.state = SafeHoldState.READY

    def trigger_safe_hold(self, *, timed_out: bool = False) -> None:
        if self.state == SafeHoldState.ESTOP_LATCHED:
            return
        if self.state != SafeHoldState.SAFE_HOLD:
            self.epoch += 1
            if timed_out:
                self.watchdog_trips += 1
        self.owner = "-"
        self.last_seq = 0
        self.state = SafeHoldState.SAFE_HOLD

    def trigger_estop_latch(self) -> None:
        if self.state != SafeHoldState.ESTOP_LATCHED:
            self.epoch += 1
            self.estop_trips += 1
        self.owner = "-"
        self.last_seq = 0
        self.state = SafeHoldState.ESTOP_LATCHED

    def clear_estop_latch(self) -> None:
        if self.state == SafeHoldState.ESTOP_LATCHED:
            self.epoch += 1
            self.owner = "-"
            self.last_seq = 0
            self.state = SafeHoldState.READY

    def check_timeout(self, now_s: float) -> bool:
        if self.state == SafeHoldState.LEASE_HELD and (now_s - self.last_command_s) > self.command_timeout_s:
            self.trigger_safe_hold(timed_out=True)
            return True
        return False

    def body_wire_state(self) -> str:
        if self.state == SafeHoldState.LEASE_HELD:
            return BodyAuthorityWire.encode_state(self.boot_id, self.epoch, "held", self.owner)
        if self.state == SafeHoldState.READY:
            return BodyAuthorityWire.encode_state(self.boot_id, self.epoch, "ready")
        return BodyAuthorityWire.encode_state(self.boot_id, self.epoch, "quiet")


class BaseRosControlAdapter(ABC):
    """Abstract base class for heterogeneous robot control adapters.

    Subclasses for Wheeled, Quadruped, UAV, Manipulator, or Humanoid platforms
    only need to implement three morphology-specific methods:
      1. `compute_safe_command(cmd, latest_telemetry)`
      2. `execute_safe_hold(reason, latched)`
      3. `verify_stationary_or_hold(samples)`
    """

    def __init__(self, manifest: dict):
        self.manifest = validate_embodiment_manifest(
            manifest,
            operating_mode=manifest.get("active_operating_mode"),
        )
        self.fsm = SafeHoldStateMachine(
            command_timeout_ms=self.manifest["watchdog"]["command_timeout_ms"],
        )
        self.samples: deque[TelemetrySample] = deque(maxlen=400)
        self.forwarded_commands = 0
        self.clamped_commands = 0
        self.perimeter_blocks = 0
        self.rejected_commands = 0
        self.last_hold_receipt: SafeHoldReceipt | None = None
        self.fsm.arm_ready()

    def record_telemetry(self, sample: TelemetrySample) -> None:
        if not all(_finite(v) for v in (sample.x_m, sample.y_m, sample.z_m, sample.yaw_rad,
                                        sample.linear_speed_mps, sample.angular_speed_radps)):
            return
        if self.samples and sample.stamp_ns < self.samples[-1].stamp_ns:
            self.samples.clear()
        self.samples.append(sample)

    @abstractmethod
    def compute_safe_command(
        self,
        cmd: ActuationCommand,
        telemetry: TelemetrySample | None,
    ) -> SafeActuation:
        """Clamp kinematics and check immediate body-envelope safety."""

    @abstractmethod
    def execute_safe_hold(self, reason: str, *, latched: bool = False) -> SafeHoldReceipt:
        """Return morphology-specific fail-safe hold receipt (zero-twist, stand-lock, hover, brake)."""

    @abstractmethod
    def verify_stationary_or_hold(self, samples: list[TelemetrySample]) -> StationaryProof:
        """Verify physical stillness / stable hold over the configured quiet window."""

    def step_command(self, cmd: ActuationCommand) -> SafeActuation:
        if self.fsm.state == SafeHoldState.ESTOP_LATCHED:
            self.rejected_commands += 1
            return SafeActuation(False, False, 0.0, 0.0, 0.0, 0.0, reason="estop_latched")
        is_zero = (
            abs(cmd.linear_x_mps) <= 1e-6
            and abs(cmd.linear_y_mps) <= 1e-6
            and abs(cmd.linear_z_mps) <= 1e-6
            and abs(cmd.angular_z_radps) <= 1e-6
            and not cmd.joint_targets
        )
        if is_zero:
            if self.fsm.state == SafeHoldState.LEASE_HELD and cmd.owner == self.fsm.owner:
                self.fsm.release_lease(cmd.owner)
            elif self.fsm.state == SafeHoldState.SAFE_HOLD:
                self.fsm.arm_ready()
            self.forwarded_commands += 1
            return SafeActuation(True, False, 0.0, 0.0, 0.0, 0.0, reason="zero_stop_forwarded")

        latest = self.samples[-1] if self.samples else None
        checked = self.compute_safe_command(cmd, latest)
        if not checked.admitted:
            self.rejected_commands += 1
            if "perimeter" in checked.reason:
                self.perimeter_blocks += 1
            self.fsm.trigger_safe_hold(timed_out=False)
            self.last_hold_receipt = self.execute_safe_hold(checked.reason, latched=False)
            return checked

        try:
            self.fsm.acquire_or_refresh_lease(cmd.owner, cmd.stamp_monotonic_s)
        except RuntimeError as exc:
            self.rejected_commands += 1
            return SafeActuation(False, False, 0.0, 0.0, 0.0, 0.0, reason=str(exc))

        self.forwarded_commands += 1
        if checked.clamped:
            self.clamped_commands += 1
        return checked

    def step_watchdog(self, now_s: float | None = None) -> SafeHoldReceipt | None:
        now = time.monotonic() if now_s is None else now_s
        if self.fsm.check_timeout(now):
            receipt = self.execute_safe_hold("command_lease_timeout", latched=False)
            self.last_hold_receipt = receipt
            return receipt
        return None

    def latch_emergency_stop(self, reason: str = "external_stop_signal") -> SafeHoldReceipt:
        self.fsm.trigger_estop_latch()
        receipt = self.execute_safe_hold(reason, latched=True)
        self.last_hold_receipt = receipt
        return receipt

    def handle_body_wire_command(self, wire: str, *, now_s: float | None = None) -> SafeActuation:
        now = time.monotonic() if now_s is None else now_s
        parsed = BodyAuthorityWire.parse_command(wire)
        if parsed["boot"] != self.fsm.boot_id or parsed["epoch"] != self.fsm.epoch:
            self.rejected_commands += 1
            return SafeActuation(False, False, 0.0, 0.0, 0.0, 0.0, reason="stale_boot_or_epoch")
        verb = parsed["verb"]
        if verb == "open":
            self.fsm.acquire_or_refresh_lease(parsed["owner"], now)
            return SafeActuation(True, False, 0.0, 0.0, 0.0, 0.0, reason="lease_opened")
        if verb == "stop":
            self.fsm.release_lease(parsed["owner"])
            self.last_hold_receipt = self.execute_safe_hold("gateway_stop", latched=False)
            return SafeActuation(True, False, 0.0, 0.0, 0.0, 0.0, reason="lease_released")
        if self.fsm.state != SafeHoldState.LEASE_HELD or self.fsm.owner != parsed["owner"]:
            self.rejected_commands += 1
            return SafeActuation(False, False, 0.0, 0.0, 0.0, 0.0, reason="lease_not_held")
        if parsed["seq"] <= self.fsm.last_seq:
            self.rejected_commands += 1
            return SafeActuation(False, False, 0.0, 0.0, 0.0, 0.0, reason="non_monotonic_sequence")
        self.fsm.last_seq = parsed["seq"]
        if parsed["linear_x_mps"] == 0. and parsed["angular_z_radps"] == 0.:
            # A zero drive is still a leased command: only the explicit stop revokes the grant.
            self.fsm.acquire_or_refresh_lease(parsed["owner"], now)
            self.forwarded_commands += 1
            return SafeActuation(True, False, 0., 0., 0., 0., reason="leased_zero")
        return self.step_command(
            ActuationCommand(
                linear_x_mps=parsed["linear_x_mps"],
                angular_z_radps=parsed["angular_z_radps"],
                owner=parsed["owner"],
                stamp_monotonic_s=now,
            )
        )

    def telemetry_snapshot(self) -> dict:
        stationary = self.verify_stationary_or_hold(list(self.samples))
        return {
            "schema_version": 1,
            "embodiment_id": self.manifest["embodiment_id"],
            "morphology": self.manifest["morphology"],
            "operating_mode": self.manifest["active_operating_mode"],
            "safe_hold_policy": self.manifest["safe_hold_policy"],
            "manifest_sha256": self.manifest["manifest_sha256"],
            "boot_id": self.fsm.boot_id,
            "epoch": self.fsm.epoch,
            "state": self.fsm.state.value,
            "lease_owner": self.fsm.owner,
            "body_wire": self.fsm.body_wire_state(),
            "forwarded_commands": self.forwarded_commands,
            "clamped_commands": self.clamped_commands,
            "perimeter_blocks": self.perimeter_blocks,
            "rejected_commands": self.rejected_commands,
            "watchdog_trips": self.fsm.watchdog_trips,
            "estop_trips": self.fsm.estop_trips,
            "stationary_verified": stationary.verified,
            "stationary_samples": stationary.sample_count,
        }
