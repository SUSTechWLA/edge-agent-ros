"""Standardized SLAM-agnostic lifecycle and observation adapter contract (SDD-069).

Isolates SLAM backend specifics (FAST-LIVO2, LIO-SAM, RTAB-Map, SLAM Toolbox,
or wheel-IMU odometry) from Edge Agent's planning, exploration, and mission
ledger layers. Consumers depend strictly on standard Odometry, MapArtifacts,
SlamResetReceipt, and SlamHealthReport.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import json
import math
from pathlib import Path
import re
import time
from typing import Any, Callable

from ros_adapter.contract import TOPIC_RE, canonical_sha256


SLAM_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,64}")
MANIFESTS_DIR = Path(__file__).resolve().parent / "slam_manifests"

SLAM_FAMILIES: dict[str, dict[str, Any]] = {
    "lidar_inertial_tight": {
        "description": "紧耦合激光-惯性/视觉里程计建图（如 FAST-LIVO2 / LIO-SAM / FAST-LIO2）",
        "supports_3d_pointcloud": True,
        "supports_2d_occupancy": False,
    },
    "rgbd_visual_slam": {
        "description": "RGB-D / 视觉回环建图（如 RTAB-Map / ORB-SLAM3）",
        "supports_3d_pointcloud": True,
        "supports_2d_occupancy": True,
    },
    "lidar_2d_slam": {
        "description": "平面二维激光栅格 SLAM（如 SLAM Toolbox / Cartographer）",
        "supports_3d_pointcloud": False,
        "supports_2d_occupancy": True,
    },
    "wheel_imu_local": {
        "description": "轮速 + 陀螺仪局部位姿与滚动占据栅格（内置 edge_perception）",
        "supports_3d_pointcloud": False,
        "supports_2d_occupancy": True,
    },
}

LEGACY_LOCALIZATION_MODE_ALIASES: dict[str, str] = {
    "INDOOR_LIVO_HOLD": "INDOOR_ODOM_HOLD",
}


class SlamLifecycleState(str, Enum):
    UNINITIALIZED = "UNINITIALIZED"
    INITIALIZING = "INITIALIZING"
    TRACKING_LOCAL = "TRACKING_LOCAL"
    GLOBAL_ALIGNED = "GLOBAL_ALIGNED"
    DEGRADED = "DEGRADED"
    LOST = "LOST"
    STOPPED = "STOPPED"


def _finite(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def normalize_localization_mode(mode: str | None) -> str:
    if not mode:
        return "UNALIGNED"
    return LEGACY_LOCALIZATION_MODE_ALIASES.get(mode, mode)


def validate_slam_manifest(manifest: dict) -> dict:
    """Validate a SlamBackendManifest v1 payload and attach its canonical SHA-256 digest."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("invalid_slam_manifest_schema_version")
    required = {
        "schema_version",
        "slam_id",
        "label",
        "family",
        "frames",
        "ros_endpoints",
        "watchdog",
        "node_signatures",
    }
    missing = required - set(manifest)
    if missing:
        raise ValueError(f"missing_slam_manifest_fields:{','.join(sorted(missing))}")
    if not isinstance(manifest["slam_id"], str) or not SLAM_ID_RE.fullmatch(manifest["slam_id"]):
        raise ValueError("invalid_slam_id")
    if not isinstance(manifest["label"], str) or not 1 <= len(manifest["label"].strip()) <= 96:
        raise ValueError("invalid_slam_label")
    family = manifest["family"]
    if family not in SLAM_FAMILIES:
        raise ValueError(f"unsupported_slam_family:{family}")

    frames = manifest["frames"]
    if not isinstance(frames, dict) or not {"global_frame", "odom_frame", "base_frame"} <= set(frames):
        raise ValueError("invalid_slam_frames")
    for k in ("global_frame", "odom_frame", "base_frame"):
        if not isinstance(frames[k], str) or not frames[k].strip():
            raise ValueError(f"invalid_slam_frame:{k}")

    endpoints = manifest["ros_endpoints"]
    if not isinstance(endpoints, dict) or "odometry" not in endpoints:
        raise ValueError("invalid_slam_ros_endpoints")
    for k, topic in endpoints.items():
        if topic is None or topic == "":
            continue
        if not isinstance(topic, str) or not TOPIC_RE.fullmatch(topic):
            raise ValueError(f"invalid_slam_endpoint:{k}")

    wd = manifest["watchdog"]
    if (
        not isinstance(wd, dict)
        or type(wd.get("odometry_timeout_ms")) is not int
        or not 100 <= wd["odometry_timeout_ms"] <= 10000
    ):
        raise ValueError("invalid_slam_watchdog")

    sigs = manifest["node_signatures"]
    if not isinstance(sigs, list) or not all(isinstance(s, str) and s.strip() for s in sigs):
        raise ValueError("invalid_slam_node_signatures")

    normalized = dict(manifest)
    normalized["manifest_sha256"] = canonical_sha256(manifest)
    return normalized


def load_slam_manifest(path_or_id: str | Path) -> dict:
    path = Path(path_or_id)
    if not path.exists() and isinstance(path_or_id, str):
        candidate = MANIFESTS_DIR / f"{path_or_id}.json"
        if candidate.is_file():
            path = candidate
    raw = json.loads(path.read_bytes())
    return validate_slam_manifest(raw)


def load_builtin_slam_manifests() -> dict[str, dict]:
    if not MANIFESTS_DIR.is_dir():
        return {}
    out: dict[str, dict] = {}
    for file in sorted(MANIFESTS_DIR.glob("*.json")):
        loaded = load_slam_manifest(file)
        out[loaded["slam_id"]] = loaded
    return out


@dataclass(frozen=True)
class SlamOdometrySample:
    stamp_ns: int
    monotonic_s: float
    x_m: float
    y_m: float
    z_m: float
    yaw_rad: float
    frame_id: str = "odom"
    child_frame_id: str = "base_foot"
    position_std_m: float = 0.02
    yaw_std_rad: float = 0.01


@dataclass(frozen=True)
class SlamResetReceipt:
    backend_id: str
    accepted: bool
    epoch_ns: int
    reason: str
    via_service: bool
    stamp_monotonic_s: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class SlamHealthReport:
    backend_id: str
    family: str
    lifecycle_state: str
    odometry_topic: str
    odometry_fresh: bool
    odometry_age_s: float | None
    sample_count: int
    reset_count: int
    global_aligned: bool
    manifest_sha256: str


class BaseSlamAdapter(ABC):
    """Unified SLAM-agnostic lifecycle & pose/map contract for Edge Agent."""

    def __init__(self, manifest: dict):
        self.manifest = validate_slam_manifest(manifest)
        self.state = SlamLifecycleState.UNINITIALIZED
        self.samples: deque[SlamOdometrySample] = deque(maxlen=256)
        self.reset_count = 0
        self.global_aligned = False
        self.last_reset_receipt: SlamResetReceipt | None = None
        self.last_error: str | None = None

    @property
    def backend_id(self) -> str:
        return self.manifest["slam_id"]

    @property
    def family(self) -> str:
        return self.manifest["family"]

    @abstractmethod
    def configure_backend(self) -> None:
        """Prepare ROS topics/services or backend driver bindings."""

    @abstractmethod
    def execute_reset_mapping(self, reason: str) -> SlamResetReceipt:
        """Reset local map epoch or invoke backend reset service."""

    @abstractmethod
    def normalize_odometry(self, sample: SlamOdometrySample) -> SlamOdometrySample | None:
        """Validate frame & finite pose kinematics before exposing pose to Edge Agent."""

    def start(self) -> SlamLifecycleState:
        self.configure_backend()
        self.state = SlamLifecycleState.INITIALIZING
        return self.state

    def stop(self) -> SlamLifecycleState:
        self.state = SlamLifecycleState.STOPPED
        return self.state

    def ingest_odometry(self, sample: SlamOdometrySample, *, global_aligned: bool | None = None) -> SlamOdometrySample | None:
        if self.state == SlamLifecycleState.STOPPED:
            return None
        normalized = self.normalize_odometry(sample)
        if normalized is None:
            self.state = SlamLifecycleState.DEGRADED
            self.last_error = "invalid_odometry_sample"
            return None
        if self.samples and normalized.stamp_ns < self.samples[-1].stamp_ns:
            self.samples.clear()
        self.samples.append(normalized)
        if global_aligned is not None:
            self.global_aligned = bool(global_aligned)
        if normalized.position_std_m > 0.50:
            self.state = SlamLifecycleState.DEGRADED
        elif self.global_aligned:
            self.state = SlamLifecycleState.GLOBAL_ALIGNED
        else:
            self.state = SlamLifecycleState.TRACKING_LOCAL
        self.last_error = None
        return normalized

    def reset_mapping(self, reason: str = "operator_or_survey_reset") -> SlamResetReceipt:
        receipt = self.execute_reset_mapping(reason)
        self.last_reset_receipt = receipt
        if receipt.accepted:
            self.reset_count += 1
            self.samples.clear()
            self.state = SlamLifecycleState.INITIALIZING
        return receipt

    def step_watchdog(self, now_s: float | None = None) -> SlamLifecycleState:
        if self.state in (SlamLifecycleState.UNINITIALIZED, SlamLifecycleState.STOPPED):
            return self.state
        now = time.monotonic() if now_s is None else now_s
        timeout_s = self.manifest["watchdog"]["odometry_timeout_ms"] / 1000.0
        if not self.samples:
            self.state = SlamLifecycleState.INITIALIZING
            return self.state
        age = now - self.samples[-1].monotonic_s
        if age > timeout_s * 2.0:
            self.state = SlamLifecycleState.LOST
        elif age > timeout_s:
            self.state = SlamLifecycleState.DEGRADED
        return self.state

    def health_snapshot(self, now_s: float | None = None) -> dict:
        now = time.monotonic() if now_s is None else now_s
        self.step_watchdog(now)
        latest = self.samples[-1] if self.samples else None
        age = round(max(0.0, now - latest.monotonic_s), 3) if latest else None
        timeout_s = self.manifest["watchdog"]["odometry_timeout_ms"] / 1000.0
        fresh = age is not None and age <= timeout_s
        report = SlamHealthReport(
            backend_id=self.backend_id,
            family=self.family,
            lifecycle_state=self.state.value,
            odometry_topic=self.manifest["ros_endpoints"]["odometry"],
            odometry_fresh=fresh,
            odometry_age_s=age,
            sample_count=len(self.samples),
            reset_count=self.reset_count,
            global_aligned=self.global_aligned,
            manifest_sha256=self.manifest["manifest_sha256"],
        )
        return {
            "schema_version": 1,
            "backend_id": report.backend_id,
            "label": self.manifest["label"],
            "family": report.family,
            "lifecycle_state": report.lifecycle_state,
            "odometry_topic": report.odometry_topic,
            "odometry_fresh": report.odometry_fresh,
            "odometry_age_s": report.odometry_age_s,
            "sample_count": report.sample_count,
            "reset_count": report.reset_count,
            "global_aligned": report.global_aligned,
            "frames": dict(self.manifest["frames"]),
            "ros_endpoints": dict(self.manifest["ros_endpoints"]),
            "manifest_sha256": report.manifest_sha256,
            **({"last_error": self.last_error} if self.last_error else {}),
        }


class RosTopicSlamAdapter(BaseSlamAdapter):
    """Concrete SLAM-agnostic adapter binding any ROS 2 SLAM backend via SlamManifest."""

    def __init__(
        self,
        manifest: dict,
        *,
        reset_callback: Callable[[str, str], tuple[bool, int, str]] | None = None,
    ):
        super().__init__(manifest)
        self._reset_callback = reset_callback
        self._configured = False

    def configure_backend(self) -> None:
        self._configured = True

    def execute_reset_mapping(self, reason: str) -> SlamResetReceipt:
        srv = self.manifest["ros_endpoints"].get("map_reset_service") or ""
        if srv and self._reset_callback is not None:
            ok, epoch_ns, detail = self._reset_callback(srv, reason)
            return SlamResetReceipt(
                backend_id=self.backend_id,
                accepted=bool(ok),
                epoch_ns=int(epoch_ns),
                reason=detail or reason,
                via_service=True,
            )
        epoch_ns = self.samples[-1].stamp_ns if self.samples else time.time_ns()
        return SlamResetReceipt(
            backend_id=self.backend_id,
            accepted=True,
            epoch_ns=int(epoch_ns),
            reason=f"soft_epoch_reset:{reason}",
            via_service=False,
        )

    def normalize_odometry(self, sample: SlamOdometrySample) -> SlamOdometrySample | None:
        if not all(
            _finite(v)
            for v in (
                sample.x_m,
                sample.y_m,
                sample.z_m,
                sample.yaw_rad,
                sample.position_std_m,
                sample.yaw_std_rad,
            )
        ):
            return None
        accepted_bases = {
            self.manifest["frames"]["base_frame"],
            "base_link",
            "base_foot",
            "body",
            "aft_mapped",
        }
        if sample.child_frame_id and sample.child_frame_id not in accepted_bases:
            return None
        expected_odom = self.manifest["frames"]["odom_frame"]
        normalized_frame = expected_odom if sample.frame_id in (expected_odom, "camera_init", "map") else sample.frame_id
        return SlamOdometrySample(
            stamp_ns=int(sample.stamp_ns),
            monotonic_s=float(sample.monotonic_s),
            x_m=float(sample.x_m),
            y_m=float(sample.y_m),
            z_m=float(sample.z_m),
            yaw_rad=math.atan2(math.sin(sample.yaw_rad), math.cos(sample.yaw_rad)),
            frame_id=normalized_frame,
            child_frame_id=self.manifest["frames"]["base_frame"],
            position_std_m=float(max(0.0, sample.position_std_m)),
            yaw_std_rad=float(max(0.0, sample.yaw_std_rad)),
        )


def create_slam_adapter(
    manifest_or_id: dict | str | Path = "fast_livo2",
    *,
    reset_callback: Callable[[str, str], tuple[bool, int, str]] | None = None,
) -> RosTopicSlamAdapter:
    """Instantiate a lifecycle-managed SLAM adapter from a manifest dict, file path, or builtin ID."""
    manifest = validate_slam_manifest(manifest_or_id) if isinstance(manifest_or_id, dict) else load_slam_manifest(manifest_or_id)
    return RosTopicSlamAdapter(manifest, reset_callback=reset_callback)
