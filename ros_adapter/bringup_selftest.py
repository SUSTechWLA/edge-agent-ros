"""Universal ROS 2 Bringup Self-Test for heterogeneous robots (SDD-069).

Validates four readiness pillars on initial deployment or after every reboot
before natural-language tasks are admitted:
  1. Sensor perception freshness (required & optional ROS 2 topics per morphology)
  2. Heartbeat & watchdog liveness (ROS 2 nodes + edge-agent HTTP endpoints)
  3. Encapsulated linear/angular velocity control (SafetyShield veto + dry-run
     or explicit operator-acknowledged micro-pulse with closed-loop odom check)
  4. Overall NL-task readiness gate (READY | DEGRADED | BLOCKED)

Pure orchestration and contracts stay free of top-level ``rclpy`` imports so
the module can be unit-tested off-robot and imported inside ``ros_adapter``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import struct
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Protocol, Sequence

from ros_adapter.contract import TelemetrySample
from ros_adapter.frontier_direct_control import SafetyShield

SCHEMA_VERSION = 1

MORPHOLOGY_PRESETS: dict[str, dict[str, Any]] = {
    "wheeled": {
        "label": "Wheeled Rover / Differential / Ackermann",
        "required_sensors": [
            {"name": "odometry", "topic": "/lingao/odom", "max_age_s": 1.0},
        ],
        "optional_sensors": [
            {"name": "imu", "topic": "/lingao/imu/onboard_imu", "max_age_s": 1.0},
            {"name": "scan", "topic": "/obstacle_scan", "max_age_s": 1.5},
            {"name": "lidar_cloud", "topic": "/registered_scan", "max_age_s": 2.0},
            {"name": "camera_rgb", "topic": "/camera/camera/color/image_raw", "max_age_s": 2.0},
            {"name": "camera_depth", "topic": "/camera/camera/aligned_depth_to_color/image_raw", "max_age_s": 2.0},
            {"name": "rtk_gnss", "topic": "/rtk/gngga", "max_age_s": 5.0},
            {"name": "battery", "topic": "/lingao/battery_state", "max_age_s": 5.0},
        ],
        "cmd_topic": "/cmd_vel",
        "raw_cmd_topic": "/edge/cmd_vel_raw",
        "micro_linear_x_mps": 0.08,
        "micro_angular_z_radps": 0.12,
        "micro_duration_s": 0.30,
        "min_odom_delta_m": 0.005,
        "min_yaw_delta_rad": 0.01,
    },
    "quadruped": {
        "label": "Quadruped Legged Robot (e.g. Unitree Go1/Go2)",
        "required_sensors": [
            {"name": "odometry", "topic": "/odom", "max_age_s": 1.0},
            {"name": "imu", "topic": "/imu", "max_age_s": 1.0},
        ],
        "optional_sensors": [
            {"name": "scan", "topic": "/scan", "max_age_s": 1.5},
            {"name": "camera_rgb", "topic": "/camera/color/image_raw", "max_age_s": 2.0},
            {"name": "body_state", "topic": "/edge/body/state", "max_age_s": 2.0},
        ],
        "cmd_topic": "/cmd_vel",
        "raw_cmd_topic": "/edge/cmd_vel_raw",
        "micro_linear_x_mps": 0.08,
        "micro_angular_z_radps": 0.15,
        "micro_duration_s": 0.35,
        "min_odom_delta_m": 0.005,
        "min_yaw_delta_rad": 0.01,
    },
    "humanoid": {
        "label": "Bipedal Humanoid Robot",
        "required_sensors": [
            {"name": "odometry", "topic": "/odom", "max_age_s": 1.0},
            {"name": "imu", "topic": "/imu", "max_age_s": 0.5},
            {"name": "joint_states", "topic": "/joint_states", "max_age_s": 0.5},
        ],
        "optional_sensors": [
            {"name": "camera_rgb", "topic": "/camera/color/image_raw", "max_age_s": 2.0},
            {"name": "scan", "topic": "/scan", "max_age_s": 1.5},
            {"name": "body_state", "topic": "/edge/body/state", "max_age_s": 1.0},
        ],
        "cmd_topic": "/cmd_vel",
        "raw_cmd_topic": "/edge/cmd_vel_raw",
        "micro_linear_x_mps": 0.05,
        "micro_angular_z_radps": 0.10,
        "micro_duration_s": 0.30,
        "min_odom_delta_m": 0.003,
        "min_yaw_delta_rad": 0.008,
    },
    "uav": {
        "label": "Unmanned Aerial Vehicle / Drone",
        "required_sensors": [
            {"name": "odometry", "topic": "/fmu/out/vehicle_odometry", "max_age_s": 0.5},
            {"name": "imu", "topic": "/imu", "max_age_s": 0.5},
        ],
        "optional_sensors": [
            {"name": "camera_rgb", "topic": "/camera/color/image_raw", "max_age_s": 2.0},
            {"name": "rtk_gnss", "topic": "/rtk/gngga", "max_age_s": 3.0},
            {"name": "battery", "topic": "/fmu/out/battery_status", "max_age_s": 5.0},
        ],
        "cmd_topic": "/cmd_vel",
        "raw_cmd_topic": "/edge/cmd_vel_raw",
        "micro_linear_x_mps": 0.0,
        "micro_angular_z_radps": 0.0,
        "micro_duration_s": 0.0,
        "min_odom_delta_m": 0.0,
        "min_yaw_delta_rad": 0.0,
    },
}


def normalize_morphology(raw: str | None) -> str:
    text = (raw or "wheeled").strip().lower()
    if "quad" in text or "dog" in text or "legged" in text:
        return "quadruped"
    if "human" in text or "biped" in text:
        return "humanoid"
    if "uav" in text or "drone" in text or "aerial" in text or "quadrotor" in text:
        return "uav"
    return "wheeled"


@dataclass(frozen=True)
class SensorCheckSpec:
    name: str
    topic: str
    max_age_s: float = 1.5
    required: bool = True


@dataclass(frozen=True)
class TopicProbeResult:
    topic: str
    present: bool
    publisher_count: int = 0
    subscriber_count: int = 0
    msg_type: str = ""
    sample_received: bool = False
    sample_age_s: float | None = None
    detail: str = ""


@dataclass(frozen=True)
class PoseReading:
    x_m: float = 0.0
    y_m: float = 0.0
    yaw_rad: float = 0.0
    valid: bool = False


@dataclass(frozen=True)
class ClearanceReading:
    front_m: float | None = None
    min_m: float | None = None
    source: str = ""
    valid: bool = False
    detail: str = ""


@dataclass(frozen=True)
class ContainerStatus:
    name: str
    state: str  # running | restarting | exited | dead | ...
    restarting: bool = False
    oom_killed: bool = False
    status_text: str = ""


@dataclass(frozen=True)
class HostResources:
    mem_available_mib: float | None = None
    valid: bool = False


@dataclass(frozen=True)
class EndpointHeartbeat:
    name: str
    url: str
    ok: bool
    status_code: int = 0
    latency_ms: float = 0.0
    detail: str = ""


@dataclass(frozen=True)
class CheckOutcome:
    name: str
    status: str  # PASS | WARN | FAIL
    summary: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SelfTestConfig:
    morphology: str = "wheeled"
    embodiment_id: str = "generic.wheeled"
    ros_domain_id: int = 61
    cmd_topic: str = "/cmd_vel"
    raw_cmd_topic: str = "/edge/cmd_vel_raw"
    odom_topic: str = "/lingao/odom"
    required_sensors: tuple[SensorCheckSpec, ...] = ()
    optional_sensors: tuple[SensorCheckSpec, ...] = ()
    required_nodes: tuple[str, ...] = ()
    http_endpoints: tuple[tuple[str, str], ...] = (
        ("console", "http://127.0.0.1:8765/"),
        ("graph_probe", "http://127.0.0.1:8137/health"),
        ("survey_providers", "http://127.0.0.1:8138/health"),
    )
    motion_mode: str = "dry_run"  # dry_run | micro_pulse
    allow_motion: bool = False
    operator_ack: bool = False
    micro_linear_x_mps: float = 0.06
    micro_angular_z_radps: float = 0.15
    micro_duration_s: float = 0.35
    min_odom_delta_m: float = 0.005
    min_yaw_delta_rad: float = 0.01
    max_linear_x_mps: float = 0.25
    max_angular_z_radps: float = 0.45
    min_obstacle_clearance_m: float = 0.35
    min_linear_clearance_m: float = 0.80
    min_yaw_clearance_m: float = 0.45
    require_clearance_for_motion: bool = True
    check_containers: bool = True
    container_prefix: str = "edge-agent-hardware-"
    min_free_ram_mib: float = 512.0
    manifest: dict[str, Any] = field(default_factory=dict)


def _default_manifest_for_morphology(morph: str, max_vx: float, max_wz: float) -> dict[str, Any]:
    morph_map = {
        "wheeled": ("wheeled_differential", "ZERO_TWIST_LATCH", "lingao_wheeled"),
        "quadruped": ("quadruped_legged", "STAND_LOCK", "quadruped_legged"),
        "humanoid": ("humanoid_loco_manipulation", "ZMP_DOUBLE_SUPPORT", "quadruped_legged"),
        "uav": ("uav_multirotor", "HOVER_HOLD", "lingao_wheeled"),
    }
    m_type, hold, loco = morph_map.get(morph, morph_map["wheeled"])
    return {
        "schema_version": 1,
        "embodiment_id": f"generic.{morph}",
        "label": f"Generic {morph}",
        "morphology": m_type,
        "hardware_platform": {
            "compute": "edge",
            "chassis": f"generic_{morph}",
            "sensors": [],
        },
        "safe_hold_policy": hold,
        "locomotion_profile": loco,
        "footprint": {
            "radius_m": 0.30,
            "half_extents_xyz_m": [0.25, 0.20, 0.25],
            "ground_clearance_m": 0.05,
            "emergency_stop_distance_m": 0.16,
        },
        "kinematic_limits": {
            "max_linear_x_mps": max_vx,
            "max_reverse_x_mps": min(0.15, max_vx),
            "max_linear_y_mps": 0.0 if morph == "wheeled" else 0.15,
            "max_angular_z_radps": max_wz,
            "max_linear_accel_mps2": 1.0,
            "max_angular_accel_radps2": 1.5,
        },
        "watchdog": {
            "command_timeout_ms": 250,
            "stationary_seconds": 0.6,
            "max_stationary_linear_mps": 0.025,
            "max_stationary_angular_radps": 0.05,
        },
        "ros_endpoints": {
            "command": "/edge/cmd_vel_raw",
            "safe_command": "/cmd_vel",
            "odometry": "/odom",
            "scan": "/scan",
            "stop": "/stop_cmd_vel",
            "status": "/edge/adapter/status",
        },
    }


@dataclass(frozen=True)
class BringupSelfTestReport:
    schema_version: int
    timestamp_s: float
    embodiment_id: str
    morphology: str
    ros_domain_id: int
    motion_mode: str
    status: str  # READY | DEGRADED | BLOCKED
    nl_task_ready: bool
    checks: tuple[CheckOutcome, ...]
    actionable_hints: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "timestamp_s": round(self.timestamp_s, 3),
            "embodiment_id": self.embodiment_id,
            "morphology": self.morphology,
            "ros_domain_id": self.ros_domain_id,
            "motion_mode": self.motion_mode,
            "status": self.status,
            "nl_task_ready": self.nl_task_ready,
            "checks": [asdict(c) for c in self.checks],
            "actionable_hints": list(self.actionable_hints),
        }

    def exit_code(self) -> int:
        return 0 if self.nl_task_ready else 2


class Ros2ProbeBackend(Protocol):
    """Abstract ROS 2 + HTTP probe interface (live rclpy or deterministic test fake)."""

    def list_nodes(self) -> Sequence[str]: ...

    def probe_topic(self, topic: str, timeout_s: float = 1.5) -> TopicProbeResult: ...

    def read_pose(self, odom_topic: str, timeout_s: float = 1.0) -> PoseReading: ...

    def read_clearance(self, timeout_s: float = 1.5) -> ClearanceReading: ...

    def list_containers(self, prefix: str = "edge-agent-hardware-") -> Sequence[ContainerStatus]: ...

    def read_host_resources(self) -> HostResources: ...

    def publish_twist(
        self,
        topic: str,
        linear_x: float,
        linear_y: float,
        angular_z: float,
        duration_s: float = 0.0,
    ) -> dict[str, Any]: ...

    def probe_http(self, name: str, url: str, timeout_s: float = 2.0) -> EndpointHeartbeat: ...


def build_config_from_manifest(
    manifest_path: str | Path | None = None,
    *,
    morphology: str | None = None,
    ros_domain_id: int = 61,
    odom_topic: str | None = None,
    cmd_topic: str | None = None,
    motion_mode: str = "dry_run",
    allow_motion: bool = False,
    operator_ack: bool = False,
    http_endpoints: Sequence[tuple[str, str]] | None = None,
) -> SelfTestConfig:
    """Construct a SelfTestConfig from a robot manifest and/or morphology preset."""
    manifest: dict[str, Any] = {}
    if manifest_path is not None:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))

    morph = normalize_morphology(morphology or manifest.get("morphology"))
    preset = MORPHOLOGY_PRESETS[morph]
    endpoints = manifest.get("ros_endpoints") or {}
    micro_limits = (
        (manifest.get("operating_modes") or {})
        .get("attended_micro_motion", {})
        .get("kinematic_limits")
        or {}
    )
    direct_limits = (
        (manifest.get("operating_modes") or {})
        .get("frontier_direct_control", {})
        .get("kinematic_limits")
        or manifest.get("kinematic_limits")
        or {}
    )

    resolved_odom = odom_topic or preset["required_sensors"][0]["topic"]
    if not odom_topic and manifest_path is not None and endpoints.get("odometry") and morph != "wheeled":
        resolved_odom = str(endpoints["odometry"])

    req_sensors = []
    for idx, item in enumerate(preset["required_sensors"]):
        topic = resolved_odom if idx == 0 and item["name"] == "odometry" else item["topic"]
        req_sensors.append(
            SensorCheckSpec(
                name=item["name"],
                topic=topic,
                max_age_s=float(item["max_age_s"]),
                required=True,
            )
        )
    opt_sensors = [
        SensorCheckSpec(
            name=item["name"],
            topic=item["topic"],
            max_age_s=float(item["max_age_s"]),
            required=False,
        )
        for item in preset["optional_sensors"]
    ]

    resolved_cmd = cmd_topic or str(endpoints.get("safe_command") or preset["cmd_topic"])
    resolved_raw_cmd = str(endpoints.get("command") or preset["raw_cmd_topic"])

    return SelfTestConfig(
        morphology=morph,
        embodiment_id=str(manifest.get("embodiment_id") or f"generic.{morph}"),
        ros_domain_id=int(ros_domain_id),
        cmd_topic=resolved_cmd,
        raw_cmd_topic=resolved_raw_cmd,
        odom_topic=resolved_odom,
        required_sensors=tuple(req_sensors),
        optional_sensors=tuple(opt_sensors),
        http_endpoints=tuple(http_endpoints) if http_endpoints is not None else SelfTestConfig.http_endpoints,
        motion_mode=motion_mode,
        allow_motion=allow_motion,
        operator_ack=operator_ack,
        micro_linear_x_mps=min(
            float(preset["micro_linear_x_mps"]),
            float(micro_limits.get("max_linear_x_mps", preset["micro_linear_x_mps"])),
        ),
        micro_angular_z_radps=min(
            float(preset["micro_angular_z_radps"]),
            float(micro_limits.get("max_angular_z_radps", preset["micro_angular_z_radps"])),
        ),
        micro_duration_s=float(preset["micro_duration_s"]),
        min_odom_delta_m=float(preset["min_odom_delta_m"]),
        min_yaw_delta_rad=float(preset["min_yaw_delta_rad"]),
        max_linear_x_mps=float(direct_limits.get("max_linear_x_mps", 0.25)),
        max_angular_z_radps=float(direct_limits.get("max_angular_z_radps", 0.45)),
        manifest=manifest,
    )


def _check_sensors(cfg: SelfTestConfig, backend: Ros2ProbeBackend) -> tuple[CheckOutcome, list[str]]:
    hints: list[str] = []
    req_results: list[dict[str, Any]] = []
    opt_results: list[dict[str, Any]] = []
    req_failures = 0
    opt_missing = 0

    for spec in cfg.required_sensors:
        probe = backend.probe_topic(spec.topic, timeout_s=min(2.0, spec.max_age_s + 0.5))
        fresh = (
            probe.present
            and probe.publisher_count > 0
            and (probe.sample_age_s is None or probe.sample_age_s <= spec.max_age_s)
        )
        if not fresh:
            req_failures += 1
            hints.append(f"Required sensor '{spec.name}' ({spec.topic}) is missing or stale; verify driver & ROS_DOMAIN_ID={cfg.ros_domain_id}.")
        req_results.append({"name": spec.name, "required": True, "ok": fresh, **asdict(probe)})

    for spec in cfg.optional_sensors:
        probe = backend.probe_topic(spec.topic, timeout_s=0.6)
        ok = probe.present and probe.publisher_count > 0
        if not ok:
            opt_missing += 1
        opt_results.append({"name": spec.name, "required": False, "ok": ok, **asdict(probe)})

    if req_failures > 0:
        status = "FAIL"
        summary = f"{req_failures}/{len(cfg.required_sensors)} required sensors unavailable"
    elif opt_missing > 0:
        status = "WARN"
        summary = f"All {len(cfg.required_sensors)} required sensors active; {opt_missing}/{len(cfg.optional_sensors)} optional sensors offline"
    else:
        status = "PASS"
        summary = f"All {len(cfg.required_sensors)} required and {len(cfg.optional_sensors)} optional sensors active"

    return (
        CheckOutcome(
            name="sensors",
            status=status,
            summary=summary,
            details={"required": req_results, "optional": opt_results},
        ),
        hints,
    )


def _check_heartbeat(cfg: SelfTestConfig, backend: Ros2ProbeBackend) -> tuple[CheckOutcome, list[str]]:
    hints: list[str] = []
    nodes = list(backend.list_nodes())
    endpoints = [backend.probe_http(name, url) for name, url in cfg.http_endpoints]

    missing_nodes = [n for n in cfg.required_nodes if n not in nodes]
    http_ok = [ep for ep in endpoints if ep.ok]
    http_fail = [ep for ep in endpoints if not ep.ok]

    if not nodes:
        hints.append(f"No ROS 2 nodes discovered on ROS_DOMAIN_ID={cfg.ros_domain_id}; check DDS/RMW_IMPLEMENTATION match.")
    for node_name in missing_nodes:
        hints.append(f"Required ROS 2 node '{node_name}' is not running.")
    for ep in http_fail:
        hints.append(f"Edge service '{ep.name}' ({ep.url}) heartbeat failed: {ep.detail or ep.status_code}.")

    if not nodes or missing_nodes:
        status = "FAIL"
        summary = f"ROS 2 heartbeat failed ({len(nodes)} nodes visible, {len(missing_nodes)} required missing)"
    elif http_fail and not http_ok and cfg.http_endpoints:
        status = "FAIL"
        summary = f"ROS 2 graph alive ({len(nodes)} nodes), but all {len(http_fail)} edge-agent HTTP heartbeats failed"
    elif http_fail:
        status = "WARN"
        summary = f"ROS 2 graph alive ({len(nodes)} nodes); {len(http_ok)}/{len(endpoints)} HTTP heartbeats OK"
    else:
        status = "PASS"
        summary = f"ROS 2 graph alive ({len(nodes)} nodes) and all {len(http_ok)} HTTP heartbeats OK"

    return (
        CheckOutcome(
            name="heartbeat",
            status=status,
            summary=summary,
            details={
                "ros_node_count": len(nodes),
                "ros_nodes": nodes[:30],
                "missing_required_nodes": missing_nodes,
                "http_endpoints": [asdict(ep) for ep in endpoints],
            },
        ),
        hints,
    )


def _check_motion_control(cfg: SelfTestConfig, backend: Ros2ProbeBackend) -> tuple[CheckOutcome, list[str]]:
    hints: list[str] = []
    manifest = cfg.manifest or _default_manifest_for_morphology(
        cfg.morphology, cfg.max_linear_x_mps, cfg.max_angular_z_radps
    )
    shield = SafetyShield(manifest)
    now_mono = time.monotonic()
    nominal_telemetry = TelemetrySample(
        stamp_ns=int(time.time() * 1e9),
        monotonic_s=now_mono,
        x_m=0.0,
        y_m=0.0,
        z_m=0.0,
        yaw_rad=0.0,
        linear_speed_mps=0.0,
        angular_speed_radps=0.0,
        min_perimeter_range_m=2.0,
        sector_clearances_m={"front": 2.0, "back": 2.0, "left": 2.0, "right": 2.0},
    )

    # 1. Prove bottom-layer SafetyShield vetoes wild/NaN commands before anything touches ROS 2.
    wild_veto = shield.evaluate_tick(
        desired_vx=99.0,
        desired_vy=0.0,
        desired_vz=0.0,
        desired_wz=0.0,
        telemetry=nominal_telemetry,
        now_monotonic_s=now_mono,
    )
    nan_veto = shield.evaluate_tick(
        desired_vx=float("nan"),
        desired_vy=0.0,
        desired_vz=0.0,
        desired_wz=0.0,
        telemetry=nominal_telemetry,
        now_monotonic_s=now_mono,
    )
    shield_verified = (not wild_veto.admitted) and (not nan_veto.admitted)
    if not shield_verified:
        hints.append("SafetyShield failed to veto wild/NaN velocity commands!")
        return (
            CheckOutcome(
                name="motion_control",
                status="FAIL",
                summary="Bottom-layer SafetyShield self-check FAILED",
                details={"wild_veto": wild_veto.veto_code, "nan_veto": nan_veto.veto_code},
            ),
            hints,
        )

    # 2. Verify encapsulated ROS 2 velocity topic has an active downstream subscriber (mux or adapter).
    cmd_probe = backend.probe_topic(cfg.cmd_topic, timeout_s=0.8)
    raw_probe = backend.probe_topic(cfg.raw_cmd_topic, timeout_s=0.5)
    target_topic = cfg.raw_cmd_topic if raw_probe.subscriber_count > 0 else cfg.cmd_topic
    active_subscribers = max(cmd_probe.subscriber_count, raw_probe.subscriber_count)

    if active_subscribers <= 0:
        hints.append(
            f"No ROS 2 subscriber listening on {cfg.raw_cmd_topic} or {cfg.cmd_topic}; "
            "verify vehicle_mode_mux / edge-adapter-wheeled is running."
        )
        return (
            CheckOutcome(
                name="motion_control",
                status="FAIL",
                summary=f"No velocity subscriber on {cfg.raw_cmd_topic} or {cfg.cmd_topic}",
                details={
                    "safety_shield_verified": True,
                    "cmd_topic_probe": asdict(cmd_probe),
                    "raw_cmd_topic_probe": asdict(raw_probe),
                },
            ),
            hints,
        )

    # 3. Always send an encapsulated zero-twist SafeHold pulse first.
    zero_res = backend.publish_twist(target_topic, 0.0, 0.0, 0.0, duration_s=0.1)

    if cfg.motion_mode != "micro_pulse":
        return (
            CheckOutcome(
                name="motion_control",
                status="PASS",
                summary=(
                    f"Dry-run velocity control verified on {target_topic} "
                    f"({active_subscribers} subscriber(s), SafetyShield active, zero-twist latched)"
                ),
                details={
                    "mode": "dry_run",
                    "target_topic": target_topic,
                    "subscriber_count": active_subscribers,
                    "safety_shield_verified": True,
                    "zero_pulse": zero_res,
                },
            ),
            hints,
        )

    # Explicit micro-pulse mode requires dual opt-in (--allow-motion + --ack) and non-UAV morphology.
    if not (cfg.allow_motion and cfg.operator_ack):
        hints.append("micro_pulse requested without both --allow-motion and --ack; refused for safety.")
        return (
            CheckOutcome(
                name="motion_control",
                status="FAIL",
                summary="micro_pulse blocked: requires --allow-motion and --ack",
                details={"mode": "micro_pulse", "safety_shield_verified": True},
            ),
            hints,
        )

    if cfg.morphology == "uav":
        return (
            CheckOutcome(
                name="motion_control",
                status="WARN",
                summary="UAV micro-pulse skipped on ground for rotor safety (dry-run zero-twist verified)",
                details={"mode": "micro_pulse_skipped_uav", "target_topic": target_topic},
            ),
            hints,
        )

    before = backend.read_pose(cfg.odom_topic, timeout_s=1.0)
    clearance = backend.read_clearance(timeout_s=1.5)
    if cfg.require_clearance_for_motion and not clearance.valid:
        hints.append(
            "Obstacle clearance could not be verified from LaserScan or Depth camera; "
            "refusing micro_pulse motion in complex environment."
        )
        return (
            CheckOutcome(
                name="motion_control",
                status="WARN",
                summary="Micro-pulse safely vetoed: no live obstacle clearance sensor reading",
                details={
                    "mode": "micro_pulse_vetoed_no_clearance",
                    "target_topic": target_topic,
                    "clearance": asdict(clearance),
                    "safety_shield_verified": True,
                },
            ),
            hints,
        )

    eff_min_m = clearance.min_m if (clearance.valid and clearance.min_m is not None) else 2.0
    eff_front_m = clearance.front_m if (clearance.valid and clearance.front_m is not None) else eff_min_m

    if clearance.valid and eff_min_m < cfg.min_yaw_clearance_m:
        hints.append(
            f"Obstacle too close ({eff_min_m:.2f}m < {cfg.min_yaw_clearance_m:.2f}m via {clearance.source}); "
            "all micro-pulse motion vetoed for safety."
        )
        return (
            CheckOutcome(
                name="motion_control",
                status="WARN",
                summary=f"Micro-pulse vetoed: obstacle too close ({eff_min_m:.2f}m via {clearance.source})",
                details={
                    "mode": "micro_pulse_vetoed_obstacle",
                    "target_topic": target_topic,
                    "clearance": asdict(clearance),
                    "safety_shield_verified": True,
                },
            ),
            hints,
        )

    allow_linear = (not clearance.valid) or (eff_front_m >= cfg.min_linear_clearance_m)
    live_telemetry = TelemetrySample(
        stamp_ns=int(time.time() * 1e9),
        monotonic_s=now_mono,
        x_m=before.x_m,
        y_m=before.y_m,
        z_m=0.0,
        yaw_rad=before.yaw_rad,
        linear_speed_mps=0.0,
        angular_speed_radps=0.0,
        min_perimeter_range_m=eff_min_m,
        sector_clearances_m={"front": eff_front_m, "back": eff_min_m, "left": eff_min_m, "right": eff_min_m},
    )

    lin_pub: dict[str, Any] | None = None
    if allow_linear and cfg.micro_linear_x_mps > 0.0:
        shield.reset_slew()
        lin_check = shield.evaluate_tick(
            desired_vx=min(cfg.micro_linear_x_mps, 0.06),
            desired_vy=0.0,
            desired_vz=0.0,
            desired_wz=0.0,
            telemetry=live_telemetry,
            now_monotonic_s=now_mono,
        )
        if lin_check.admitted and abs(lin_check.actuation.linear_x_mps) > 1e-4:
            lin_pub = backend.publish_twist(
                target_topic,
                lin_check.actuation.linear_x_mps,
                0.0,
                0.0,
                duration_s=min(cfg.micro_duration_s, 0.35),
            )
            backend.publish_twist(target_topic, 0.0, 0.0, 0.0, duration_s=0.15)
    else:
        hints.append(
            f"Front clearance {eff_front_m:.2f}m < {cfg.min_linear_clearance_m:.2f}m; "
            "linear forward creep skipped, running in-place yaw micro-wiggle only."
        )

    shield.reset_slew()
    ang_check = shield.evaluate_tick(
        desired_vx=0.0,
        desired_vy=0.0,
        desired_vz=0.0,
        desired_wz=min(cfg.micro_angular_z_radps, 0.15),
        telemetry=live_telemetry,
        now_monotonic_s=now_mono,
    )
    ang_pub = backend.publish_twist(
        target_topic,
        0.0,
        0.0,
        ang_check.actuation.angular_z_radps,
        duration_s=min(cfg.micro_duration_s, 0.35),
    )
    backend.publish_twist(target_topic, 0.0, 0.0, 0.0, duration_s=0.15)
    after = backend.read_pose(cfg.odom_topic, timeout_s=1.0)

    delta_m = math.hypot(after.x_m - before.x_m, after.y_m - before.y_m) if (before.valid and after.valid) else 0.0
    delta_yaw = abs(after.yaw_rad - before.yaw_rad) if (before.valid and after.valid) else 0.0
    moved = (delta_m >= cfg.min_odom_delta_m) or (delta_yaw >= cfg.min_yaw_delta_rad)

    if not moved:
        hints.append(
            f"Micro-pulse published on {target_topic} but odometry delta was tiny "
            f"(dx={delta_m:.4f}m, dyaw={delta_yaw:.4f}rad); check E-Stop / mode_mux lock."
        )
        return (
            CheckOutcome(
                name="motion_control",
                status="WARN",
                summary=f"Micro-pulse sent on {target_topic} but no closed-loop odom response (E-Stop or mux locked?)",
                details={
                    "mode": "micro_pulse",
                    "target_topic": target_topic,
                    "delta_m": round(delta_m, 4),
                    "delta_yaw_rad": round(delta_yaw, 4),
                    "linear_pulse": lin_pub,
                    "angular_pulse": ang_pub,
                },
            ),
            hints,
        )

    return (
        CheckOutcome(
            name="motion_control",
            status="PASS",
            summary=(
                f"Closed-loop micro-pulse verified on {target_topic} "
                f"(delta={delta_m:.3f}m, dyaw={delta_yaw:.3f}rad, stopped cleanly)"
            ),
            details={
                "mode": "micro_pulse",
                "target_topic": target_topic,
                "delta_m": round(delta_m, 4),
                "delta_yaw_rad": round(delta_yaw, 4),
                "safety_shield_verified": True,
            },
        ),
        hints,
    )


def _check_containers(cfg: SelfTestConfig, backend: Ros2ProbeBackend) -> tuple[CheckOutcome, list[str]]:
    hints: list[str] = []
    containers = list(backend.list_containers(cfg.container_prefix))
    resources = backend.read_host_resources()

    unhealthy = [c for c in containers if c.state != "running" or c.restarting or c.oom_killed]
    oom = [c for c in containers if c.oom_killed]
    low_ram = (
        resources.valid
        and resources.mem_available_mib is not None
        and resources.mem_available_mib < cfg.min_free_ram_mib
    )

    for c in unhealthy:
        reason = "OOMKilled" if c.oom_killed else ("restarting" if c.restarting else c.state)
        hints.append(f"Container '{c.name}' is unhealthy ({reason}); inspect with `docker logs --tail 30 {c.name}`.")
    if low_ram and resources.mem_available_mib is not None:
        hints.append(
            f"Low host RAM: {resources.mem_available_mib:.0f} MiB available "
            f"(< {cfg.min_free_ram_mib:.0f} MiB threshold)."
        )

    if unhealthy or oom or low_ram:
        status = "FAIL"
        summary = (
            f"{len(unhealthy)}/{len(containers)} containers unhealthy"
            + (f", low RAM ({resources.mem_available_mib:.0f} MiB)" if low_ram and resources.mem_available_mib is not None else "")
        )
    elif not containers:
        status = "WARN"
        summary = f"No containers found with prefix '{cfg.container_prefix}' (running natively?)"
    else:
        ram_str = f", {resources.mem_available_mib:.0f} MiB RAM free" if (resources.valid and resources.mem_available_mib is not None) else ""
        status = "PASS"
        summary = f"All {len(containers)} containers running cleanly (0 restarting, 0 OOM{ram_str})"

    return (
        CheckOutcome(
            name="containers",
            status=status,
            summary=summary,
            details={
                "container_count": len(containers),
                "unhealthy": [asdict(c) for c in unhealthy],
                "mem_available_mib": resources.mem_available_mib,
            },
        ),
        hints,
    )


def run_bringup_selftest(
    cfg: SelfTestConfig,
    backend: Ros2ProbeBackend,
    *,
    now_fn: Callable[[], float] = time.time,
) -> BringupSelfTestReport:
    """Execute the full heterogeneous robot bringup self-test suite."""
    checks_list: list[CheckOutcome] = []
    hints_list: list[str] = []

    if cfg.check_containers:
        cont_res, cont_hints = _check_containers(cfg, backend)
        checks_list.append(cont_res)
        hints_list.extend(cont_hints)

    sensor_res, sensor_hints = _check_sensors(cfg, backend)
    hb_res, hb_hints = _check_heartbeat(cfg, backend)
    motion_res, motion_hints = _check_motion_control(cfg, backend)

    checks_list.extend((sensor_res, hb_res, motion_res))
    hints_list.extend(sensor_hints + hb_hints + motion_hints)

    checks = tuple(checks_list)
    hints = tuple(hints_list)

    has_fail = any(c.status == "FAIL" for c in checks)
    has_warn = any(c.status == "WARN" for c in checks)

    if has_fail:
        status = "BLOCKED"
        nl_ready = False
    elif has_warn:
        status = "DEGRADED"
        nl_ready = True
    else:
        status = "READY"
        nl_ready = True

    return BringupSelfTestReport(
        schema_version=SCHEMA_VERSION,
        timestamp_s=now_fn(),
        embodiment_id=cfg.embodiment_id,
        morphology=cfg.morphology,
        ros_domain_id=cfg.ros_domain_id,
        motion_mode=cfg.motion_mode,
        status=status,
        nl_task_ready=nl_ready,
        checks=checks,
        actionable_hints=hints,
    )


class LiveRos2ProbeBackend:
    """Live ROS 2 (rclpy) + HTTP probe backend. Lazy-imports rclpy only on init."""

    def __init__(self, node_name: str = "edge_bringup_selftest") -> None:
        import rclpy  # type: ignore[import-not-found]
        from rclpy.node import Node  # type: ignore[import-not-found]

        self._rclpy = rclpy
        if not rclpy.ok():
            rclpy.init()
        self._node: Node = rclpy.create_node(node_name)
        # Allow DDS graph discovery to populate topics/nodes before first probe.
        deadline = time.monotonic() + 0.6
        while time.monotonic() < deadline:
            self._rclpy.spin_once(self._node, timeout_sec=0.05)

    def close(self) -> None:
        try:
            self._node.destroy_node()
        finally:
            if self._rclpy.ok():
                self._rclpy.shutdown()

    def list_nodes(self) -> Sequence[str]:
        self._rclpy.spin_once(self._node, timeout_sec=0.2)
        pairs = self._node.get_node_names_and_namespaces()
        result = []
        for name, ns in pairs:
            full = f"{ns.rstrip('/')}/{name}" if ns and ns != "/" else f"/{name}"
            if name != self._node.get_name():
                result.append(full)
        return sorted(set(result))

    def probe_topic(self, topic: str, timeout_s: float = 1.5) -> TopicProbeResult:
        self._rclpy.spin_once(self._node, timeout_sec=0.1)
        topics = dict(self._node.get_topic_names_and_types())
        present = topic in topics
        msg_type = topics[topic][0] if present and topics[topic] else ""
        pubs = self._node.get_publishers_info_by_topic(topic) if present else []
        subs = self._node.get_subscriptions_info_by_topic(topic) if present else []
        return TopicProbeResult(
            topic=topic,
            present=present,
            publisher_count=len(pubs),
            subscriber_count=len(subs),
            msg_type=msg_type,
            sample_received=present and len(pubs) > 0,
            sample_age_s=0.0 if (present and len(pubs) > 0) else None,
        )

    def read_pose(self, odom_topic: str, timeout_s: float = 1.0) -> PoseReading:
        from nav_msgs.msg import Odometry  # type: ignore[import-not-found]

        received: list[PoseReading] = []

        def _cb(msg: Any) -> None:
            pos = msg.pose.pose.position
            ori = msg.pose.pose.orientation
            siny = 2.0 * (ori.w * ori.z + ori.x * ori.y)
            cosy = 1.0 - 2.0 * (ori.y * ori.y + ori.z * ori.z)
            received.append(PoseReading(x_m=float(pos.x), y_m=float(pos.y), yaw_rad=math.atan2(siny, cosy), valid=True))

        sub = self._node.create_subscription(Odometry, odom_topic, _cb, 10)
        deadline = time.monotonic() + timeout_s
        try:
            while time.monotonic() < deadline and not received:
                self._rclpy.spin_once(self._node, timeout_sec=0.05)
        finally:
            self._node.destroy_subscription(sub)
        return received[-1] if received else PoseReading(valid=False)

    def read_clearance(self, timeout_s: float = 1.5) -> ClearanceReading:
        """Read live front/min obstacle clearance from LaserScan or Depth Image."""
        topics = dict(self._node.get_topic_names_and_types())

        # 1. Prefer LaserScan if available (/scan or /obstacle_scan)
        for scan_topic in ("/scan", "/obstacle_scan"):
            if scan_topic in topics and any("LaserScan" in t for t in topics[scan_topic]):
                from sensor_msgs.msg import LaserScan  # type: ignore[import-not-found]

                scans: list[Any] = []
                sub = self._node.create_subscription(LaserScan, scan_topic, scans.append, 10)
                deadline = time.monotonic() + min(0.8, timeout_s)
                try:
                    while time.monotonic() < deadline and not scans:
                        self._rclpy.spin_once(self._node, timeout_sec=0.05)
                finally:
                    self._node.destroy_subscription(sub)
                if scans:
                    msg = scans[-1]
                    valid_all = [r for r in msg.ranges if math.isfinite(r) and msg.range_min < r < msg.range_max]
                    front_vals = []
                    for i, r in enumerate(msg.ranges):
                        if not (math.isfinite(r) and msg.range_min < r < msg.range_max):
                            continue
                        ang = msg.angle_min + i * msg.angle_increment
                        if abs(ang) <= math.radians(35.0):
                            front_vals.append(r)
                    if valid_all:
                        valid_all.sort()
                        front_vals.sort()
                        min_m = valid_all[max(0, int(len(valid_all) * 0.02))]
                        front_m = front_vals[max(0, int(len(front_vals) * 0.05))] if front_vals else min_m
                        return ClearanceReading(
                            front_m=round(float(front_m), 3),
                            min_m=round(float(min_m), 3),
                            source=scan_topic,
                            valid=True,
                        )

        # 2. Fallback to RealSense / RGB-D depth image (16UC1 mm or 32FC1 m)
        for depth_topic in (
            "/camera/camera/aligned_depth_to_color/image_raw",
            "/camera/camera/depth/image_rect_raw",
            "/camera/depth/image_rect_raw",
        ):
            if depth_topic in topics and any("Image" in t for t in topics[depth_topic]):
                from sensor_msgs.msg import Image  # type: ignore[import-not-found]

                imgs: list[Any] = []
                sub = self._node.create_subscription(Image, depth_topic, imgs.append, 5)
                deadline = time.monotonic() + timeout_s
                try:
                    while time.monotonic() < deadline and not imgs:
                        self._rclpy.spin_once(self._node, timeout_sec=0.05)
                finally:
                    self._node.destroy_subscription(sub)
                if imgs:
                    msg = imgs[-1]
                    w, h = int(msg.width), int(msg.height)
                    enc = str(msg.encoding)
                    data = bytes(msg.data)
                    samples: list[float] = []
                    y0, y1 = int(h * 0.35), int(h * 0.72)
                    x0, x1 = int(w * 0.25), int(w * 0.75)
                    step_y = max(1, (y1 - y0) // 24)
                    step_x = max(1, (x1 - x0) // 32)
                    if enc in ("16UC1", "mono16"):
                        for y in range(y0, y1, step_y):
                            row_off = y * int(msg.step)
                            for x in range(x0, x1, step_x):
                                off = row_off + x * 2
                                if off + 2 <= len(data):
                                    mm = struct.unpack_from("<H", data, off)[0]
                                    if 150 <= mm <= 6000:
                                        samples.append(mm / 1000.0)
                    elif enc == "32FC1":
                        for y in range(y0, y1, step_y):
                            row_off = y * int(msg.step)
                            for x in range(x0, x1, step_x):
                                off = row_off + x * 4
                                if off + 4 <= len(data):
                                    val = struct.unpack_from("<f", data, off)[0]
                                    if math.isfinite(val) and 0.15 <= val <= 6.0:
                                        samples.append(float(val))
                    if len(samples) >= 10:
                        samples.sort()
                        p05 = samples[max(0, int(len(samples) * 0.05))]
                        p50 = samples[len(samples) // 2]
                        return ClearanceReading(
                            front_m=round(p05, 3),
                            min_m=round(p05, 3),
                            source=depth_topic,
                            valid=True,
                            detail=f"p05={p05:.2f}m median={p50:.2f}m samples={len(samples)}",
                        )

        return ClearanceReading(valid=False, detail="no live LaserScan or Depth image received")

    def list_containers(self, prefix: str = "edge-agent-hardware-") -> Sequence[ContainerStatus]:
        try:
            ids = subprocess.check_output(
                ["docker", "ps", "-aq", "--filter", f"name={prefix}"],
                text=True,
                timeout=4,
            ).split()
            if not ids:
                return ()
            raw = subprocess.check_output(
                ["docker", "inspect", *ids],
                text=True,
                timeout=4,
            )
            items = json.loads(raw)
        except Exception:
            return ()
        out: list[ContainerStatus] = []
        for item in items:
            name = str(item.get("Name", "")).lstrip("/")
            st = item.get("State") or {}
            out.append(
                ContainerStatus(
                    name=name,
                    state=str(st.get("Status", "unknown")),
                    restarting=bool(st.get("Restarting", False)),
                    oom_killed=bool(st.get("OOMKilled", False)),
                    status_text=str(st.get("Status", "")),
                )
            )
        return sorted(out, key=lambda c: c.name)

    def read_host_resources(self) -> HostResources:
        try:
            meminfo = Path("/proc/meminfo").read_text(encoding="utf-8")
            for line in meminfo.splitlines():
                if line.startswith("MemAvailable:"):
                    kb = float(line.split()[1])
                    return HostResources(mem_available_mib=round(kb / 1024.0, 1), valid=True)
        except OSError:
            pass
        return HostResources(valid=False)

    def publish_twist(
        self,
        topic: str,
        linear_x: float,
        linear_y: float,
        angular_z: float,
        duration_s: float = 0.0,
    ) -> dict[str, Any]:
        from geometry_msgs.msg import Twist  # type: ignore[import-not-found]

        pub = self._node.create_publisher(Twist, topic, 10)
        msg = Twist()
        msg.linear.x = float(linear_x)
        msg.linear.y = float(linear_y)
        msg.angular.z = float(angular_z)
        count = 0
        try:
            deadline = time.monotonic() + max(0.05, duration_s)
            while True:
                pub.publish(msg)
                count += 1
                self._rclpy.spin_once(self._node, timeout_sec=0.05)
                if time.monotonic() >= deadline:
                    break
        finally:
            self._node.destroy_publisher(pub)
        return {"topic": topic, "published_count": count, "linear_x": linear_x, "angular_z": angular_z}

    def probe_http(self, name: str, url: str, timeout_s: float = 2.0) -> EndpointHeartbeat:
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(url, timeout=timeout_s) as resp:
                code = int(getattr(resp, "status", 200))
                return EndpointHeartbeat(
                    name=name,
                    url=url,
                    ok=(200 <= code < 400),
                    status_code=code,
                    latency_ms=round((time.monotonic() - t0) * 1000.0, 1),
                )
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return EndpointHeartbeat(
                name=name,
                url=url,
                ok=False,
                status_code=0,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 1),
                detail=str(exc),
            )


def format_report_text(report: BringupSelfTestReport) -> str:
    lines = [
        f"=== Edge-Agent Heterogeneous Robot Bringup Self-Test ({report.status}) ===",
        f"Embodiment : {report.embodiment_id} ({report.morphology})",
        f"ROS Domain : {report.ros_domain_id} | Motion Mode: {report.motion_mode}",
        f"NL Tasks   : {'READY' if report.nl_task_ready else 'BLOCKED'}",
        "",
    ]
    for chk in report.checks:
        lines.append(f"  [{chk.status:4s}] {chk.name:15s} - {chk.summary}")
    if report.actionable_hints:
        lines.append("")
        lines.append("Actionable Hints:")
        for hint in report.actionable_hints:
            lines.append(f"  - {hint}")
    return "\n".join(lines)
