#!/usr/bin/env python3
"""Immutable OCI release builder, site manifest renderer, and verifier for Orin NX (SDD-094 / SDD-095).

Replaces source-branch (`deploy/robot`) board clones with immutable, digest-pinned
multi-stage ARM64 OCI runtime images (`docker/Dockerfile.orin-runtime`) + minimal
site-only configuration (`/home/cas/edge-site`). Zero third-party dependencies.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
VALID_ACCESS_MODES = ("observe_only", "attended_local", "attended_lan")
FORBIDDEN_MOUNT_MARKERS = (
    "/opt/edge-rel",
    "/edge-agent-ros",
    "/current/repo",
    "/current/install",
    ":/opt/edge/console/web",
    ":/opt/edge/ros_adapter",
    ":/opt/edge/src/",
)
REQUIRED_VOLUMES = (
    "edge-agent-hardware_state",
    "edge-agent-hardware_task-state",
    "edge-agent-hardware_survey-maps",
    "edge-agent-hardware_survey-state",
    "edge-agent-hardware_module-sources",
    "edge-agent-hardware_console-history",
    "edge-agent-hardware_author-events",
    "edge-agent-hardware_supervisor-state",
)
REQUIRED_REALTIME_SECTIONS = (
    "/edge_core:",
    "/edge_gateway:",
    "/edge_perception:",
)


def resolve_site_posture(
    *,
    access_mode: str = "attended_local",
    console_bind: str | None = None,
    operator_network_ack: bool = False,
) -> dict[str, Any]:
    """Resolve and validate unified motion authorization & Console network/UI posture (SDD-095 P1-5)."""
    if access_mode not in VALID_ACCESS_MODES:
        raise ValueError(f"access_mode must be one of {VALID_ACCESS_MODES}, got {access_mode!r}")

    if access_mode == "observe_only":
        bind = (console_bind or "127.0.0.1").strip()
        if bind in ("0.0.0.0", "::") and not operator_network_ack:
            raise ValueError("exposing Console on 0.0.0.0/:: requires --operator-network-ack")
        return {
            "access_mode": "observe_only",
            "console_bind": bind,
            "console_observe_only": True,
            "allow_hardware_survey": False,
            "hardware_autonomy_ack": False,
            "survey_mode": "simulation",
            "require_native_shield": True,
            "operator_network_ack": bool(operator_network_ack),
        }

    if access_mode == "attended_local":
        bind = (console_bind or "127.0.0.1").strip()
        if bind != "127.0.0.1":
            raise ValueError("attended_local mode requires console_bind='127.0.0.1'; use attended_lan for LAN exposure")
        return {
            "access_mode": "attended_local",
            "console_bind": "127.0.0.1",
            "console_observe_only": False,
            "allow_hardware_survey": True,
            "hardware_autonomy_ack": True,
            "survey_mode": "attended_hardware",
            "require_native_shield": True,
            "operator_network_ack": False,
        }

    # attended_lan
    if not operator_network_ack:
        raise ValueError("attended_lan mode exposes task proxy over LAN and requires explicit --operator-network-ack")
    bind = (console_bind or "0.0.0.0").strip()
    return {
        "access_mode": "attended_lan",
        "console_bind": bind,
        "console_observe_only": False,
        "allow_hardware_survey": True,
        "hardware_autonomy_ack": True,
        "survey_mode": "attended_hardware",
        "require_native_shield": True,
        "operator_network_ack": True,
    }


def render_realtime_params(
    *,
    revision: str,
    wheeled_operating_mode: str = "attended_micro_motion",
    max_linear_mps: float = 0.22,
    max_angular_radps: float = 0.80,
) -> str:
    """Render complete ROS 2 parameter YAML required by edge_realtime_node (SDD-095 P1-3)."""
    short_rev = (revision or "unknown").strip()[:7]
    return f"""/**:
  ros__parameters:
    site_bounds_xyxy_m: [-500.0, -500.0, 500.0, 500.0]

/edge_core:
  ros__parameters:
    motion_deadline_s: 600
    core_http_port: 8129
    core_http_bind: "127.0.0.1"
    attest_idle_ledger: true

/edge_gateway:
  ros__parameters:
    motion_deadline_s: 580
    enable_wheeled_adapter: true
    wheeled_manifest_path: "/opt/edge/ros_adapter/manifests/lingao_orin_nx_wheeled.json"
    wheeled_operating_mode: "{wheeled_operating_mode}"
    adapter_status_topic: "/edge/adapter/status"
    stop_topic: "/stop_cmd_vel"
    require_scan: true
    odom_frame_id: "odom"
    base_frame_id: "base_foot"
    scan_frame_id: "laser_link"
    max_linear_mps: {float(max_linear_mps):.2f}
    max_angular_radps: {float(max_angular_radps):.2f}
    max_linear_accel_mps2: 0.45
    max_angular_accel_radps2: 1.60
    enable_path_action: true
    local_planner: "footprint_follow"
    trajectory_tracker: "regulated_pursuit"
    dynamic_observer: "none"
    dynamic_policy: "none"
    vehicle_profile: "/opt/edge/src/edge_gateway/config/footprints/lingao-archive-v1.json"
    footprint_margin_m: 0.22
    scan_source_id: "lingao.fused.scan"
    scan_calibration: "lingao.nominal.scan.v1"
    scan_origin_x_m: 0.08
    scan_range_resolution_m: 0.02

/edge_perception:
  ros__parameters:
    odom_topic: "/lingao/odom"
    imu_topic: "/livox/imu_192_168_123_210"
    scan_topic: "/scan"
    base_frame: "base_foot"
    odom_frame: "odom"
    imu_frame: "livox_frame"
    laser_frame: "laser_link"
    lidar_x: 0.08
    lidar_y: 0.0
    lidar_yaw: 0.0
    scan_origin_x_m: 0.08
    rolling_grid: true
    grid_cells: 240
    resolution_m: 0.10
    map_publish_hz: 5.0
    enable_mid360_filter: true
    enable_scan_fusion: true
    cloud_reliable_qos: false
    cloud_sub_depth: 24
    cloud_coalesce_hz: 10.0
    min_full_sweep_points: 1200
    max_coalesced_points: 24000
    enable_viz_fusion: true
    viz_publish_hz: 5.0
    viz_preview_topic: "/edge/perception/viz_preview"
    imu_summary_topic: "/edge/perception/imu_summary"
    rgb_topic: "/camera/camera/color/image_raw"
    camera_info_topic: "/camera/camera/color/camera_info"
    active_calibration_path: "/var/lib/edge-calibration/active_calibration.json"
    front_cloud_topic: "/livox/lidar_192_168_123_210"
    rear_cloud_topic: "/livox/lidar_192_168_123_211"
    front_filtered_topic: "/livox/lidar_front/filtered"
    rear_filtered_topic: "/livox/lidar_rear/filtered"
    depth_topic: "/camera/camera/aligned_depth_to_color/image_raw"
    map_reset_service: "/edge/survey/reset_mapping"
    viz_shm_path: "/dev/shm/edge_perception_viz.json"
    plugin_version: "edge_perception_cpp@2.4.1-coalesced-{short_rev}"
"""


def render_immutable_compose(
    *,
    image_ref: str,
    revision: str,
    release_id: str,
    site_dir: str = "/home/cas/edge-site",
    ros_distro: str = "humble",
    ros_domain_id: int = 61,
    robot_id: str = "lingao-orin-nx-01",
    gnss_origin_lla: str = "29.9330272 120.5680267 15.985",
    access_mode: str = "attended_local",
    console_bind: str | None = None,
    operator_network_ack: bool = False,
) -> str:
    """Render a zero-source, immutable-image 3-container compose file for Jetson Orin NX."""
    if not image_ref or not image_ref.strip():
        raise ValueError("image_ref is required")
    if not revision or not revision.strip():
        raise ValueError("revision is required")
    posture = resolve_site_posture(
        access_mode=access_mode,
        console_bind=console_bind,
        operator_network_ack=operator_network_ack,
    )
    hw_ack = "1" if posture["hardware_autonomy_ack"] else "0"
    allow_hw_survey = "1" if posture["allow_hardware_survey"] else "0"
    observe_only = "1" if posture["console_observe_only"] else "0"
    req_shield = "1" if posture["require_native_shield"] else "0"
    survey_mode = posture["survey_mode"]
    bind_addr = posture["console_bind"]

    return f"""# Immutable 3-Container Edge Runtime for LingAo + NVIDIA Jetson Orin NX (SDD-094 / SDD-095).
# Release: {release_id} (source={revision}, posture={posture['access_mode']})
# Zero host source mounts: all C++20 binaries, libraries, Python control-plane, and web UI
# are baked immutably inside {image_ref}.
# External companion containers kept untouched: edge-livox-driver2, edge-agent-hardware-native-remote-1.
name: edge-orin

x-edge-common: &edge-common
  image: {image_ref}
  pull_policy: never
  network_mode: host
  ipc: host
  init: true
  restart: unless-stopped
  stop_grace_period: 6s
  logging:
    driver: local
    options: {{max-size: "10m", max-file: "3"}}
  environment: &edge-env
    ROS_DISTRO: {ros_distro}
    ROS_DOMAIN_ID: "{ros_domain_id}"
    ROS_LOCALHOST_ONLY: "1"
    RMW_IMPLEMENTATION: rmw_fastrtps_cpp
    ROS_HOME: /tmp/ros
    ROS_LOG_DIR: /tmp/ros/log
    OMP_NUM_THREADS: "1"
    OPENBLAS_NUM_THREADS: "1"
    MALLOC_ARENA_MAX: "2"
    PYTHONDONTWRITEBYTECODE: "1"
    EDGE_REVISION: {revision}

services:
  realtime:
    <<: *edge-common
    cpus: "1.20"
    mem_limit: 256m
    memswap_limit: 256m
    pids_limit: 96
    tmpfs:
      - /tmp:size=32m
    environment:
      <<: *edge-env
      EDGE_ACTIVE_CALIBRATION_PATH: /var/lib/edge-calibration/active_calibration.json
    volumes:
      - state:/var/lib/edge-agent
      - {site_dir}/calibration-state:/var/lib/edge-calibration:ro
      - ./realtime-params.yaml:/etc/edge/realtime-params.yaml:ro
    command:
      - /opt/edge/install/lib/edge_gateway/edge_realtime_node
      - --threads
      - "3"
      - --tracking-pose-topic
      - /edge/perception/pose
      - --gateway-cmd-topic
      - /edge/cmd_vel_raw
      - --gateway-scan-topic
      - /scan
      - --ros-args
      - --params-file
      - /etc/edge/realtime-params.yaml

  control-plane:
    <<: *edge-common
    depends_on:
      - realtime
    cpus: "0.85"
    mem_limit: 256m
    memswap_limit: 256m
    pids_limit: 128
    tmpfs:
      - /tmp:size=32m
    working_dir: /opt/edge
    environment:
      <<: *edge-env
      PYTHONPATH: /opt/edge:/opt/edge/agent
      EDGE_CORE_BRIDGE_URL: http://127.0.0.1:8129
      EDGE_FAST_GRID_LIB: /opt/edge/install/lib/libedge_fast_grid.so
      EDGE_SAFETY_SHIELD_LIB: /opt/edge/install/lib/libedge_safety_shield.so
      EDGE_REQUIRE_NATIVE_SHIELD: "{req_shield}"
      EDGE_SESSION_WAL_MODE: "1"
      EDGE_AGENT_BIND: 127.0.0.1
      EDGE_AGENT_PORT: "8090"
      EDGE_AGENT_MAX_HTTP_WORKERS: "12"
      EDGE_TASK_DIR: /var/lib/edge-tasks
      EDGE_EXTRA_PLUGIN_DIR: /etc/edge/hardware-autonomy/tools
      EDGE_SKILLS_DIR: /opt/edge/plugins/skills
      EDGE_OLLAMA_URL: http://127.0.0.1:8134
      EDGE_OLLAMA_MODEL: deepseek-flash
      EDGE_OLLAMA_THINK: "false"
      EDGE_ENABLE_FACTS: "1"
      EDGE_FACTS_BIND: 127.0.0.1
      EDGE_FACTS_PORT: "8091"
      EDGE_ENABLE_SESSION: "1"
      EDGE_SESSION_BIND: 127.0.0.1
      EDGE_SESSION_PORT: "8126"
      EDGE_SESSION_SOURCE: http://127.0.0.1:8765
      EDGE_SESSION_JOURNAL: /var/lib/edge-module-sources/session.default/module-events.sqlite
      EDGE_ENABLE_EVIDENCE: "1"
      EDGE_EVIDENCE_BIND: 127.0.0.1
      EDGE_EVIDENCE_PORT: "8125"
      EDGE_EVIDENCE_SOURCE: http://127.0.0.1:8765
      EDGE_EVIDENCE_JOURNAL: /var/lib/edge-module-sources/evidence.query/module-events.sqlite
      EDGE_ENABLE_MODEL_PROVIDER: "1"
      EDGE_MODEL_BIND: 127.0.0.1
      EDGE_MODEL_PORT: "8134"
      EDGE_MODEL_ROUTES: /etc/edge/model-routes
      EDGE_MODEL_JOURNAL: /var/lib/edge-module-sources/model_provider/module-events.sqlite
      EDGE_MODEL_SURVEY_VISION: deepseek-flash
      EDGE_MODEL_LOCAL_URL: http://127.0.0.1:11434
      EDGE_SURVEY_MODE: {survey_mode}
      EDGE_HARDWARE_AUTONOMY_ACK: "{hw_ack}"
      EDGE_SURVEY_BIND: 127.0.0.1
      EDGE_SURVEY_PORT: "8139"
      EDGE_SURVEY_CONFIG: /etc/edge/hardware-autonomy/site-default.json
      EDGE_SURVEY_STATE: /var/lib/survey/sessions.json
      EDGE_SURVEY_REGISTRY: /etc/edge/hardware-autonomy/runtime
      EDGE_SURVEY_AGENT: http://127.0.0.1:8090
      EDGE_SURVEY_DYNAMIC_RECOVERY: "1"
      EDGE_SURVEY_CLEARANCE_TIMEOUT_S: "38"
      EDGE_SURVEY_AUTONOMOUS_SKIP: "1"
      EDGE_ODOM_FRAME: odom
      EDGE_MAPS_STATE: /var/lib/edge-survey-maps
      EDGE_ACTIVE_CALIBRATION_PATH: /var/lib/edge-calibration/active_calibration.json
      EDGE_ENABLE_GNSS_BRIDGE: "1"
      EDGE_SLAM_BRIDGE_BACKEND: python
      EDGE_GNSS_BRIDGE_ARGS: >-
        --origin-lla {gnss_origin_lla}
        --odom-topic /edge/perception/pose
        --rtk-topic /rtk/gngga
        --slam-backend auto
        --external-scan-fusion
        --scan-out-topic /scan
        --scan-frame-id laser_link
    volumes:
      - task-state:/var/lib/edge-tasks
      - survey-maps:/var/lib/edge-survey-maps
      - survey-state:/var/lib/survey
      - module-sources:/var/lib/edge-module-sources
      - {site_dir}/calibration-state:/var/lib/edge-calibration:ro
      - {site_dir}/model-routes:/etc/edge/model-routes:ro
      - {site_dir}/secrets/deepseek-api-key:/run/secrets/deepseek-api-key:ro
    command:
      - python3
      - -B
      - /opt/edge/scripts/embedded_control_plane.py

  console:
    <<: *edge-common
    depends_on:
      - realtime
      - control-plane
    cpus: "0.50"
    mem_limit: 192m
    memswap_limit: 192m
    pids_limit: 64
    tmpfs:
      - /tmp:size=24m
    environment:
      <<: *edge-env
      PYTHONPATH: /opt/edge:/opt/edge/console/server
      EDGE_WEB_DIR: /opt/edge/console/web
      EDGE_ENVIRONMENT: hardware
      EDGE_ROBOT_ID: {robot_id}
      EDGE_HTTP_BIND: {bind_addr}
      EDGE_HTTP_PORT: "8765"
      EDGE_CONSOLE_OBSERVE_ONLY: "{observe_only}"
      EDGE_ALLOW_HARDWARE_SURVEY: "{allow_hw_survey}"
      EDGE_AGENT_URL: http://127.0.0.1:8090
      EDGE_SURVEY_URL: http://127.0.0.1:8139
      EDGE_CALIBRATION_URL: http://127.0.0.1:8141
      EDGE_TELEMETRY_RETENTION_DAYS: "7"
      EDGE_TELEMETRY_MAX_SAMPLES: "2880"
      EDGE_TELEMETRY_MAX_MB: "64"
      EDGE_CONSOLE_STATE_CACHE_MS: "150"
      EDGE_PREFER_CPP_DATA_PLANE: "1"
      EDGE_BASE_FRAME: base_foot
      EDGE_IMU_FRAME: livox_frame
      EDGE_SCAN_FRAME: laser_link
      EDGE_ODOM_FRAME: odom
      EDGE_SCAN_MOUNT: '{{"x":0.08,"y":0.0,"z":0.2,"yaw":0.0}}'
      EDGE_FRONT_CLOUD_TOPIC: /livox/lidar_192_168_123_210
      EDGE_REAR_CLOUD_TOPIC: /livox/lidar_192_168_123_211
      EDGE_RTK_TOPIC: /rtk/gngga
      EDGE_ACTIVE_CALIBRATION_PATH: /var/lib/edge-calibration/active_calibration.json
      EDGE_RECALIBRATION_INTERVAL_DAYS: "30"
      EDGE_USE_CPP_VIZ: "1"
      EDGE_CPP_VIZ_TOPIC: /edge/perception/viz_preview
      EDGE_CPP_VIZ_SHM_PATH: /dev/shm/edge_perception_viz.json
      EDGE_IMU_TOPIC: /edge/perception/imu_summary
      EDGE_USE_CPP_MAP_SHM: "1"
      EDGE_JOURNAL_SOURCES: >-
        {{"plugin.author":"/var/lib/edge-author-events/module-events.sqlite",
         "plugin.publisher":"/etc/edge/plugins/derived/.history/module-events.sqlite",
         "plugin.manager":"/etc/edge/plugins/runtime/.history/module-events.sqlite",
         "plugin.supervisor":"/var/lib/edge-supervisor/module-events.sqlite"}}
    volumes:
      - state:/var/lib/edge-agent:ro
      - author-events:/var/lib/edge-author-events:ro
      - supervisor-state:/var/lib/edge-supervisor:ro
      - module-sources:/var/lib/edge-module-sources:ro
      - console-history:/var/lib/edge-console
      - {site_dir}/calibration-state:/var/lib/edge-calibration:ro
    command:
      - python3
      - -B
      - /opt/edge/console/server/main.py
      - --ros-args
      - -r
      - /scan:=/scan
      - -r
      - /imu:=/edge/perception/imu_summary
      - -r
      - /odom:=/lingao/odom
      - -r
      - /cmd_vel:=/cmd_vel

volumes:
  state:
    external: true
    name: edge-agent-hardware_state
  task-state:
    external: true
    name: edge-agent-hardware_task-state
  survey-maps:
    external: true
    name: edge-agent-hardware_survey-maps
  survey-state:
    external: true
    name: edge-agent-hardware_survey-state
  module-sources:
    external: true
    name: edge-agent-hardware_module-sources
  console-history:
    external: true
    name: edge-agent-hardware_console-history
  author-events:
    external: true
    name: edge-agent-hardware_author-events
  supervisor-state:
    external: true
    name: edge-agent-hardware_supervisor-state
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_release_manifest(
    *,
    release_id: str,
    source_revision: str,
    image_tag: str,
    image_id: str,
    architecture: str = "arm64",
    os_name: str = "linux",
    size_bytes: int = 0,
    bundle_filename: str | None = None,
    bundle_sha256: str | None = None,
    site_posture: dict[str, Any] | None = None,
    artifacts_sha256: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "delivery_mode": "immutable_oci_zero_source",
        "release_id": release_id,
        "source_revision": source_revision,
        "image": {
            "tag": image_tag,
            "id": image_id,
            "platform": f"{os_name}/{architecture}",
            "size_bytes": int(size_bytes),
        },
        "site_posture": site_posture,
        "artifacts_sha256": artifacts_sha256,
        "bundle": {
            "filename": bundle_filename,
            "sha256": bundle_sha256,
        } if bundle_filename else None,
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _extract_env_value(compose_text: str, key: str) -> str | None:
    m = re.search(rf"^\s*{re.escape(key)}:\s*['\"]?([^'\"\n#]+)['\"]?\s*$", compose_text, flags=re.MULTILINE)
    return m.group(1).strip() if m else None


def verify_immutable_release_dir(release_dir: Path) -> list[str]:
    """Return a list of policy violations for a site release directory (empty = PASS)."""
    errors: list[str] = []
    manifest_path = release_dir / "release-manifest.json"
    compose_path = release_dir / "compose.orin.yaml"
    params_path = release_dir / "realtime-params.yaml"
    if not manifest_path.is_file():
        errors.append("missing release-manifest.json")
    if not compose_path.is_file():
        errors.append("missing compose.orin.yaml")
    if not params_path.is_file():
        errors.append("missing realtime-params.yaml")
    if (release_dir / "repo").exists() or (release_dir / ".git").exists():
        errors.append("host source tree found inside immutable release directory")
    if (release_dir / "install").exists():
        errors.append("host build install tree found inside immutable release directory")
    if errors:
        return errors

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [f"invalid release-manifest.json: {exc}"]

    if manifest.get("delivery_mode") != "immutable_oci_zero_source":
        errors.append("delivery_mode must be immutable_oci_zero_source")
    img = manifest.get("image") or {}
    img_id = str(img.get("id") or "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", img_id):
        errors.append(f"image.id must be a valid sha256 digest, got {img_id!r}")
    if img.get("platform") != "linux/arm64":
        errors.append(f"image.platform must be linux/arm64, got {img.get('platform')!r}")
    if not str(manifest.get("source_revision") or "").strip():
        errors.append("missing source_revision in manifest")

    artifacts = manifest.get("artifacts_sha256")
    if not isinstance(artifacts, dict):
        errors.append("missing artifacts_sha256 map in release-manifest.json")
    else:
        for fname, fpath in (("compose.orin.yaml", compose_path), ("realtime-params.yaml", params_path)):
            expected_sha = artifacts.get(fname)
            if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
                errors.append(f"missing or invalid sha256 for {fname} in release-manifest.json")
            else:
                actual_sha = sha256_file(fpath)
                if actual_sha != expected_sha:
                    errors.append(f"{fname} sha256 mismatch: expected {expected_sha}, got {actual_sha}")

    params_text = params_path.read_text(encoding="utf-8")
    for section in REQUIRED_REALTIME_SECTIONS:
        if section not in params_text:
            errors.append(f"realtime-params.yaml missing required section {section}")

    compose_text = compose_path.read_text(encoding="utf-8")
    for marker in FORBIDDEN_MOUNT_MARKERS:
        if marker in compose_text:
            errors.append(f"forbidden host source mount marker in compose.orin.yaml: {marker}")
    for vol in REQUIRED_VOLUMES:
        if vol not in compose_text:
            errors.append(f"missing required external volume: {vol}")
    if "pull_policy: never" not in compose_text:
        errors.append("compose.orin.yaml must enforce pull_policy: never for offline field autonomy")
    if "./realtime-params.yaml:/etc/edge/realtime-params.yaml:ro" not in compose_text:
        errors.append("compose.orin.yaml must mount ./realtime-params.yaml relative to release directory")

    # SDD-095 P1-5: Verify motion authorization, Console hardware survey gate, and network exposure parity
    hw_ack = _extract_env_value(compose_text, "EDGE_HARDWARE_AUTONOMY_ACK")
    allow_survey = _extract_env_value(compose_text, "EDGE_ALLOW_HARDWARE_SURVEY")
    observe_only = _extract_env_value(compose_text, "EDGE_CONSOLE_OBSERVE_ONLY")
    http_bind = _extract_env_value(compose_text, "EDGE_HTTP_BIND")
    posture = manifest.get("site_posture") or {}

    if hw_ack == "1" and allow_survey != "1":
        errors.append("inconsistent posture: EDGE_HARDWARE_AUTONOMY_ACK=1 requires Console EDGE_ALLOW_HARDWARE_SURVEY=1")
    if observe_only == "1" and (hw_ack == "1" or allow_survey == "1"):
        errors.append("inconsistent posture: EDGE_CONSOLE_OBSERVE_ONLY=1 conflicts with hardware motion/survey authorization")
    if observe_only != "1" and http_bind in ("0.0.0.0", "::"):
        if posture.get("access_mode") != "attended_lan" or posture.get("operator_network_ack") is not True:
            errors.append("writable Console bound to 0.0.0.0/:: requires site_posture access_mode=attended_lan and operator_network_ack=true")
    return errors


def cmd_render_site(args: argparse.Namespace) -> int:
    posture = resolve_site_posture(
        access_mode=args.access_mode,
        console_bind=args.console_bind or None,
        operator_network_ack=bool(args.operator_network_ack),
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    compose = render_immutable_compose(
        image_ref=args.image_ref,
        revision=args.revision,
        release_id=args.release_id,
        site_dir=args.site_dir,
        ros_distro=args.ros_distro,
        ros_domain_id=args.ros_domain_id,
        robot_id=args.robot_id,
        access_mode=args.access_mode,
        console_bind=args.console_bind or None,
        operator_network_ack=bool(args.operator_network_ack),
    )
    compose_path = out_dir / "compose.orin.yaml"
    compose_path.write_text(compose, encoding="utf-8", newline="\n")

    params_path = out_dir / "realtime-params.yaml"
    if args.realtime_params:
        src_params = Path(args.realtime_params)
        if not src_params.is_file():
            raise ValueError(f"--realtime-params file does not exist: {src_params}")
        shutil.copyfile(src_params, params_path)
    else:
        params_path.write_text(
            render_realtime_params(revision=args.revision),
            encoding="utf-8",
            newline="\n",
        )

    artifacts_sha = {
        "compose.orin.yaml": sha256_file(compose_path),
        "realtime-params.yaml": sha256_file(params_path),
    }
    manifest = build_release_manifest(
        release_id=args.release_id,
        source_revision=args.revision,
        image_tag=args.image_ref,
        image_id=args.image_id,
        architecture=args.arch,
        size_bytes=args.size_bytes,
        site_posture=posture,
        artifacts_sha256=artifacts_sha,
    )
    (out_dir / "release-manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    errs = verify_immutable_release_dir(out_dir)
    if errs:
        raise ValueError("rendered release failed self-verification: " + "; ".join(errs))
    print(f"Rendered immutable release at {out_dir}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    errors = verify_immutable_release_dir(Path(args.release_dir))
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print(f"OK: {args.release_dir} passed immutable zero-source release checks")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    revision = args.revision or subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    short_rev = revision[:7]
    release_id = args.release_id or f"v1.2.3-{short_rev}"
    image_tag = args.tag or f"edge-agent-ros/orin-runtime:{release_id}"
    cmd = [
        "docker", "build",
        "-f", str(ROOT / "docker" / "Dockerfile.orin-runtime"),
        "--build-arg", f"ROS_DISTRO={args.ros_distro}",
        "--build-arg", f"EDGE_REVISION={revision}",
    ]
    if args.platform:
        cmd.extend(["--platform", args.platform])
    if args.ubuntu_mirror:
        cmd.extend(["--build-arg", f"UBUNTU_MIRROR={args.ubuntu_mirror}"])
    if args.ros_mirror:
        cmd.extend(["--build-arg", f"ROS_MIRROR={args.ros_mirror}"])
    cmd.extend(["-t", image_tag, str(ROOT)])
    subprocess.run(cmd, check=True)

    info = json.loads(subprocess.check_output(["docker", "image", "inspect", image_tag], text=True))[0]
    image_id = info["Id"]
    arch = info.get("Architecture", "unknown")
    os_name = info.get("Os", "linux")
    size_bytes = int(info.get("Size", 0))

    bundle_name = None
    bundle_sha = None
    if args.export_dir:
        export_dir = Path(args.export_dir)
        export_dir.mkdir(parents=True, exist_ok=True)
        bundle_name = f"edge-orin-{release_id}-{arch}.tar.gz"
        bundle_path = export_dir / bundle_name
        with bundle_path.open("wb") as out_fh:
            save = subprocess.Popen(["docker", "save", image_tag], stdout=subprocess.PIPE)
            gzip_p = subprocess.Popen(["gzip", "-1"], stdin=save.stdout, stdout=out_fh)
            assert save.stdout is not None
            save.stdout.close()
            if gzip_p.wait() != 0 or save.wait() != 0:
                raise RuntimeError("failed to export compressed OCI bundle")
        bundle_sha = sha256_file(bundle_path)
        (export_dir / f"{bundle_name}.sha256").write_text(f"{bundle_sha}  {bundle_name}\n", encoding="utf-8")

    manifest = build_release_manifest(
        release_id=release_id,
        source_revision=revision,
        image_tag=image_tag,
        image_id=image_id,
        architecture=arch,
        os_name=os_name,
        size_bytes=size_bytes,
        bundle_filename=bundle_name,
        bundle_sha256=bundle_sha,
    )
    if args.render_site_dir:
        cmd_render_site(argparse.Namespace(
            out_dir=args.render_site_dir,
            image_ref=image_tag,
            image_id=image_id,
            revision=revision,
            release_id=release_id,
            site_dir=args.site_dir,
            ros_distro=args.ros_distro,
            ros_domain_id=args.ros_domain_id,
            robot_id=args.robot_id,
            arch=arch,
            size_bytes=size_bytes,
            access_mode=args.access_mode,
            console_bind=args.console_bind,
            operator_network_ack=args.operator_network_ack,
            realtime_params=args.realtime_params,
        ))
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_render = sub.add_parser(
        "render-site",
        help="Render zero-source compose.orin.yaml, realtime-params.yaml, and release-manifest.json",
    )
    p_render.add_argument("--out-dir", required=True)
    p_render.add_argument("--image-ref", required=True)
    p_render.add_argument("--image-id", required=True)
    p_render.add_argument("--revision", required=True)
    p_render.add_argument("--release-id", required=True)
    p_render.add_argument("--site-dir", default="/home/cas/edge-site")
    p_render.add_argument("--ros-distro", default="humble")
    p_render.add_argument("--ros-domain-id", type=int, default=61)
    p_render.add_argument("--robot-id", default="lingao-orin-nx-01")
    p_render.add_argument("--arch", default="arm64")
    p_render.add_argument("--size-bytes", type=int, default=0)
    p_render.add_argument("--access-mode", choices=VALID_ACCESS_MODES, default="attended_local")
    p_render.add_argument("--console-bind", default="")
    p_render.add_argument("--operator-network-ack", action="store_true")
    p_render.add_argument("--realtime-params", default="")
    p_render.set_defaults(func=cmd_render_site)

    p_verify = sub.add_parser("verify", help="Verify an immutable release directory has zero host source mounts")
    p_verify.add_argument("release_dir")
    p_verify.set_defaults(func=cmd_verify)

    p_build = sub.add_parser("build", help="Build docker/Dockerfile.orin-runtime and emit release manifest")
    p_build.add_argument("--tag", default="")
    p_build.add_argument("--release-id", default="")
    p_build.add_argument("--revision", default="")
    p_build.add_argument("--ros-distro", default="humble")
    p_build.add_argument("--platform", default="")
    p_build.add_argument("--ubuntu-mirror", default="")
    p_build.add_argument("--ros-mirror", default="")
    p_build.add_argument("--export-dir", default="")
    p_build.add_argument("--render-site-dir", default="")
    p_build.add_argument("--site-dir", default="/home/cas/edge-site")
    p_build.add_argument("--ros-domain-id", type=int, default=61)
    p_build.add_argument("--robot-id", default="lingao-orin-nx-01")
    p_build.add_argument("--access-mode", choices=VALID_ACCESS_MODES, default="attended_local")
    p_build.add_argument("--console-bind", default="")
    p_build.add_argument("--operator-network-ack", action="store_true")
    p_build.add_argument("--realtime-params", default="")
    p_build.set_defaults(func=cmd_build)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
