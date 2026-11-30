"""Unit tests for universal heterogeneous robot ROS 2 bringup self-test (SDD-069)."""

from __future__ import annotations

from pathlib import Path
import unittest

from ros_adapter.bringup_selftest import (
    EndpointHeartbeat,
    PoseReading,
    TopicProbeResult,
    build_config_from_manifest,
    format_report_text,
    run_bringup_selftest,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeRos2Backend:
    def __init__(
        self,
        *,
        nodes: list[str] | None = None,
        topics: dict[str, TopicProbeResult] | None = None,
        http_ok: bool = True,
        poses: list[PoseReading] | None = None,
    ) -> None:
        self._nodes = nodes if nodes is not None else ["/lingao_base_driver", "/vehicle_mode_mux", "/edge_core_node"]
        self._topics = topics or {}
        self._http_ok = http_ok
        self._poses = list(poses or [PoseReading(0.0, 0.0, 0.0, True), PoseReading(0.03, 0.0, 0.04, True)])
        self.published: list[dict] = []

    def list_nodes(self) -> list[str]:
        return list(self._nodes)

    def probe_topic(self, topic: str, timeout_s: float = 1.5) -> TopicProbeResult:
        if topic in self._topics:
            return self._topics[topic]
        return TopicProbeResult(topic=topic, present=False, publisher_count=0, subscriber_count=0)

    def read_pose(self, odom_topic: str, timeout_s: float = 1.0) -> PoseReading:
        if len(self._poses) > 1:
            return self._poses.pop(0)
        return self._poses[0]

    def publish_twist(
        self,
        topic: str,
        linear_x: float,
        linear_y: float,
        angular_z: float,
        duration_s: float = 0.0,
    ) -> dict:
        entry = {
            "topic": topic,
            "linear_x": linear_x,
            "linear_y": linear_y,
            "angular_z": angular_z,
            "duration_s": duration_s,
        }
        self.published.append(entry)
        return entry

    def probe_http(self, name: str, url: str, timeout_s: float = 2.0) -> EndpointHeartbeat:
        return EndpointHeartbeat(
            name=name,
            url=url,
            ok=self._http_ok,
            status_code=200 if self._http_ok else 0,
            latency_ms=4.2,
            detail="" if self._http_ok else "connection refused",
        )


def _nominal_topics(odom_topic: str, extra: list[str] | None = None) -> dict[str, TopicProbeResult]:
    out = {
        odom_topic: TopicProbeResult(odom_topic, True, publisher_count=1, sample_received=True, sample_age_s=0.05),
        "/cmd_vel": TopicProbeResult("/cmd_vel", True, publisher_count=0, subscriber_count=1),
        "/edge/cmd_vel_raw": TopicProbeResult("/edge/cmd_vel_raw", True, publisher_count=0, subscriber_count=1),
    }
    for t in extra or []:
        out[t] = TopicProbeResult(t, True, publisher_count=1, sample_received=True, sample_age_s=0.05)
    return out


class BringupSelfTestSuite(unittest.TestCase):
    def test_lingao_wheeled_manifest_dry_run_ready(self) -> None:
        cfg = build_config_from_manifest(
            REPO_ROOT / "ros_adapter/manifests/lingao_orin_nx_wheeled.json",
            ros_domain_id=61,
            motion_mode="dry_run",
        )
        topics = _nominal_topics(
            "/lingao/odom",
            [
                "/lingao/imu/onboard_imu",
                "/obstacle_scan",
                "/registered_scan",
                "/camera/camera/color/image_raw",
                "/camera/camera/aligned_depth_to_color/image_raw",
                "/rtk/gngga",
                "/lingao/battery_state",
            ],
        )
        backend = _FakeRos2Backend(topics=topics)
        report = run_bringup_selftest(cfg, backend)
        self.assertEqual(report.status, "READY")
        self.assertTrue(report.nl_task_ready)
        self.assertEqual(report.exit_code(), 0)
        # Dry run publishes only zero-twist SafeHold
        self.assertEqual(len(backend.published), 1)
        self.assertEqual(backend.published[0]["linear_x"], 0.0)
        self.assertEqual(backend.published[0]["angular_z"], 0.0)
        self.assertIn("READY", format_report_text(report))

    def test_missing_required_sensor_blocks_nl_tasks(self) -> None:
        cfg = build_config_from_manifest(morphology="quadruped", ros_domain_id=61)
        # Missing /imu which is required for quadruped
        backend = _FakeRos2Backend(topics=_nominal_topics("/odom"))
        report = run_bringup_selftest(cfg, backend)
        self.assertEqual(report.status, "BLOCKED")
        self.assertFalse(report.nl_task_ready)
        self.assertEqual(report.exit_code(), 2)

    def test_micro_pulse_requires_dual_opt_in_and_verifies_odom_delta(self) -> None:
        cfg_no_ack = build_config_from_manifest(
            REPO_ROOT / "ros_adapter/manifests/lingao_orin_nx_wheeled.json",
            motion_mode="micro_pulse",
            allow_motion=True,
            operator_ack=False,
        )
        backend = _FakeRos2Backend(topics=_nominal_topics("/lingao/odom"))
        blocked = run_bringup_selftest(cfg_no_ack, backend)
        self.assertEqual(blocked.status, "BLOCKED")

        cfg_ok = build_config_from_manifest(
            REPO_ROOT / "ros_adapter/manifests/lingao_orin_nx_wheeled.json",
            motion_mode="micro_pulse",
            allow_motion=True,
            operator_ack=True,
        )
        backend_ok = _FakeRos2Backend(topics=_nominal_topics("/lingao/odom"))
        report = run_bringup_selftest(cfg_ok, backend_ok)
        self.assertIn(report.status, ("READY", "DEGRADED"))
        self.assertTrue(report.nl_task_ready)
        # Must end with zero-twist stop
        self.assertEqual(backend_ok.published[-1]["linear_x"], 0.0)
        self.assertEqual(backend_ok.published[-1]["angular_z"], 0.0)

    def test_humanoid_and_uav_morphologies(self) -> None:
        cfg_humanoid = build_config_from_manifest(morphology="humanoid")
        backend_h = _FakeRos2Backend(topics=_nominal_topics("/odom", ["/imu", "/joint_states"]))
        rep_h = run_bringup_selftest(cfg_humanoid, backend_h)
        self.assertTrue(rep_h.nl_task_ready)
        self.assertEqual(rep_h.morphology, "humanoid")

        cfg_uav = build_config_from_manifest(
            morphology="uav",
            motion_mode="micro_pulse",
            allow_motion=True,
            operator_ack=True,
        )
        backend_u = _FakeRos2Backend(topics=_nominal_topics("/fmu/out/vehicle_odometry", ["/imu"]))
        rep_u = run_bringup_selftest(cfg_uav, backend_u)
        self.assertEqual(rep_u.morphology, "uav")
        self.assertEqual(rep_u.status, "DEGRADED")  # micro-pulse safely skipped for UAV rotors
        self.assertTrue(rep_u.nl_task_ready)


if __name__ == "__main__":
    unittest.main()
