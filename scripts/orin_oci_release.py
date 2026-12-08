#!/usr/bin/env python3
"""Immutable OCI release builder, site manifest renderer, and verifier for Orin NX (SDD-094 AC-8).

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
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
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
) -> str:
    """Render a zero-source, immutable-image 3-container compose file for Jetson Orin NX."""
    if not image_ref or not image_ref.strip():
        raise ValueError("image_ref is required")
    if not revision or not revision.strip():
        raise ValueError("revision is required")
    return f"""# Immutable 3-Container Edge Runtime for LingAo + NVIDIA Jetson Orin NX (SDD-094 AC-8).
# Release: {release_id} (source={revision})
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
      - {site_dir}/current/realtime-params.yaml:/etc/edge/realtime-params.yaml:ro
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
      EDGE_SURVEY_MODE: attended_hardware
      EDGE_HARDWARE_AUTONOMY_ACK: "1"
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
      EDGE_HTTP_BIND: 0.0.0.0
      EDGE_HTTP_PORT: "8765"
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
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "delivery_mode": "immutable_oci_zero_source",
        "release_id": release_id,
        "source_revision": source_revision,
        "image": {
            "tag": image_tag,
            "id": image_id,
            "platform": f"{os_name}/{architecture}",
            "size_bytes": int(size_bytes),
        },
        "bundle": {
            "filename": bundle_filename,
            "sha256": bundle_sha256,
        } if bundle_filename else None,
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def verify_immutable_release_dir(release_dir: Path) -> list[str]:
    """Return a list of policy violations for a site release directory (empty = PASS)."""
    errors: list[str] = []
    manifest_path = release_dir / "release-manifest.json"
    compose_path = release_dir / "compose.orin.yaml"
    if not manifest_path.is_file():
        errors.append("missing release-manifest.json")
    if not compose_path.is_file():
        errors.append("missing compose.orin.yaml")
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

    compose_text = compose_path.read_text(encoding="utf-8")
    for marker in FORBIDDEN_MOUNT_MARKERS:
        if marker in compose_text:
            errors.append(f"forbidden host source mount marker in compose.orin.yaml: {marker}")
    for vol in REQUIRED_VOLUMES:
        if vol not in compose_text:
            errors.append(f"missing required external volume: {vol}")
    if "pull_policy: never" not in compose_text:
        errors.append("compose.orin.yaml must enforce pull_policy: never for offline field autonomy")
    return errors


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_render_site(args: argparse.Namespace) -> int:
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
    )
    (out_dir / "compose.orin.yaml").write_text(compose, encoding="utf-8", newline="\n")
    manifest = build_release_manifest(
        release_id=args.release_id,
        source_revision=args.revision,
        image_tag=args.image_ref,
        image_id=args.image_id,
        architecture=args.arch,
        size_bytes=args.size_bytes,
    )
    (out_dir / "release-manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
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
    release_id = args.release_id or f"v1.2.2-{short_rev}"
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
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_render = sub.add_parser("render-site", help="Render zero-source compose.orin.yaml and release-manifest.json")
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
    p_build.set_defaults(func=cmd_build)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
