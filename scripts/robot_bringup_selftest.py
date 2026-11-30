#!/usr/bin/env python3
"""CLI entrypoint for universal heterogeneous robot ROS 2 bringup self-test (SDD-069).

Usage (safe zero-motion dry-run on first deploy or reboot):
  python3 scripts/robot_bringup_selftest.py \
    --manifest ros_adapter/manifests/lingao_orin_nx_wheeled.json \
    --ros-domain-id 61

Usage (attended micro-motion verification with closed-loop odom check):
  python3 scripts/robot_bringup_selftest.py \
    --manifest ros_adapter/manifests/lingao_orin_nx_wheeled.json \
    --ros-domain-id 61 --motion-mode micro_pulse --allow-motion --ack
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ros_adapter.bringup_selftest import (
    LiveRos2ProbeBackend,
    build_config_from_manifest,
    format_report_text,
    run_bringup_selftest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Universal ROS 2 bringup self-test for wheeled, quadruped, humanoid, and UAV robots."
    )
    parser.add_argument("--manifest", help="Path to ros_adapter manifest JSON.")
    parser.add_argument(
        "--morphology",
        choices=["wheeled", "quadruped", "humanoid", "uav"],
        help="Override robot morphology preset.",
    )
    parser.add_argument(
        "--ros-domain-id",
        type=int,
        default=int(os.environ.get("ROS_DOMAIN_ID", "61")),
        help="ROS_DOMAIN_ID to probe (default: env ROS_DOMAIN_ID or 61).",
    )
    parser.add_argument("--odom-topic", help="Override odometry topic.")
    parser.add_argument("--cmd-topic", help="Override velocity command topic.")
    parser.add_argument(
        "--motion-mode",
        choices=["dry_run", "micro_pulse"],
        default="dry_run",
        help="dry_run (default, zero motion) or micro_pulse (requires --allow-motion --ack).",
    )
    parser.add_argument("--allow-motion", action="store_true", help="Permit bounded micro-pulse motion.")
    parser.add_argument("--ack", action="store_true", help="Operator physical-safety acknowledgment.")
    parser.add_argument("--console-url", default="http://127.0.0.1:8765/", help="Console URL.")
    parser.add_argument("--graph-probe-url", default="http://127.0.0.1:8137/health", help="ROS graph probe URL.")
    parser.add_argument("--survey-url", default="http://127.0.0.1:8138/health", help="Survey providers health URL.")
    parser.add_argument("--skip-http", action="store_true", help="Skip edge-agent HTTP heartbeat checks (ROS-only).")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON report.")
    args = parser.parse_args(argv)

    os.environ["ROS_DOMAIN_ID"] = str(args.ros_domain_id)
    endpoints = () if args.skip_http else (
        ("console", args.console_url),
        ("graph_probe", args.graph_probe_url),
        ("survey_providers", args.survey_url),
    )
    cfg = build_config_from_manifest(
        args.manifest,
        morphology=args.morphology,
        ros_domain_id=args.ros_domain_id,
        odom_topic=args.odom_topic,
        cmd_topic=args.cmd_topic,
        motion_mode=args.motion_mode,
        allow_motion=args.allow_motion,
        operator_ack=args.ack,
        http_endpoints=endpoints,
    )

    backend = LiveRos2ProbeBackend()
    try:
        report = run_bringup_selftest(cfg, backend)
    finally:
        backend.close()

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(format_report_text(report))
    return report.exit_code()


if __name__ == "__main__":
    raise SystemExit(main())
