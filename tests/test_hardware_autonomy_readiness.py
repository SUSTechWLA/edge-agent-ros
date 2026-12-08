"""Contract and unit verification for SDD-069 real-robot autonomy readiness & SLAM-agnostic ROS graph inspection."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from console.server import exploration_mission
from exploration.survey_freshness import observation_issue
from exploration.survey_service import validate_survey_runtime_env
from exploration.survey_session import Survey, _parse_local_xy_query
from perception.slam_gnss_bridge import (
    build_localization_status_payload,
    extract_cloud_message_xyz,
    fuse_asymmetric_lidars_to_scan,
    unpack_pointcloud2_xyz,
)
from perception.slam_map_builder import build_semantic_map_from_point_cloud
from perception import livo_map_builder, rtk_livo_bridge
from edge_contracts.gnss_enu import SingleAntennaRtkAligner, enu_to_lla
from ros_adapter.contract import load_embodiment_manifest
from ros_adapter.graph_inspector import (
    detect_active_slam_backend,
    evaluate_ros_graph_readiness,
    qos_compatible,
)
from ros_adapter.slam_adapter import (
    SlamLifecycleState,
    SlamOdometrySample,
    create_slam_adapter,
    load_builtin_slam_manifests,
    normalize_localization_mode,
)
from scripts import release_robot


class _StubRover:
    def __init__(self, snap):
        self._snap = snap
        self.observations = []
        self.motion_events = []
        self.action_results = {}
        self.dispatched = []

    def snapshot(self):
        return self._snap

    def begin(self):
        return 1_700_000_000_000_000_000

    def dispatch_path(self, op, points):
        self.dispatched.append((op, points))
        return SimpleNamespace(accepted=True, state="RUNNING")

    def dispatch(self, op, goal):
        self.dispatched.append((op, [goal]))
        return SimpleNamespace(accepted=True, state="RUNNING")

    def status(self, _op):
        return SimpleNamespace(state="RUNNING")

    def stop(self, _op):
        return SimpleNamespace(accepted=True)


class HardwareAutonomyReadinessTests(unittest.TestCase):
    def test_ac1_wall_clock_freshness_without_gazebo_clock(self):
        now_mono = 100.0
        ts = 1_732_000_000_000_000_000
        pose = (ts, 99.6, {"frame": "odom", "x": 0.0, "y": 0.0, "yaw": 0.0})
        grid = (ts - 200_000_000, 99.2, {"frame": "odom"})
        scan = (ts - 50_000_000, 99.7, 2.4)

        # Simulation mode requires /clock
        self.assertEqual(
            observation_issue(now_mono, False, None, pose, grid, scan, require_sim_clock=True),
            {"sensor": "clock", "reason": "missing"},
        )
        # Hardware wall-clock mode passes cleanly with clock=None when sensors are fresh & coherent
        self.assertIsNone(
            observation_issue(now_mono, False, None, pose, grid, scan, require_sim_clock=False)
        )
        # Inter-sensor timestamp skew > 1.5s on scan is rejected in wall-clock mode
        skewed_scan = (ts - 2_200_000_000, 99.8, 2.4)
        issue = observation_issue(now_mono, False, None, pose, grid, skewed_scan, require_sim_clock=False)
        self.assertEqual(issue["sensor"], "scan")
        self.assertEqual(issue["reason"], "inter_sensor_stamp_skew")

    def test_ac1_validate_survey_runtime_env_gates_hardware_ack(self):
        with self.assertRaises(SystemExit):
            validate_survey_runtime_env({"EDGE_SURVEY_MODE": "attended_hardware", "ROS_DOMAIN_ID": "61"})

        spec = validate_survey_runtime_env({
            "EDGE_SURVEY_MODE": "attended_hardware",
            "EDGE_HARDWARE_AUTONOMY_ACK": "1",
            "ROS_DOMAIN_ID": "61",
        })
        self.assertEqual(spec["environment"], "hardware")
        self.assertFalse(spec["use_sim_clock"])
        self.assertTrue(spec["allow_soft_epoch_reset"])
        self.assertIn("front_mid360", spec["scan_frames"])
        self.assertIn("body", spec["base_frames"])

        sim_spec = validate_survey_runtime_env({
            "EDGE_SURVEY_MODE": "isolated_gazebo",
            "GZ_PARTITION": "sdd058_unit_check",
            "ROS_DOMAIN_ID": "88",
        })
        self.assertEqual(sim_spec["environment"], "simulation")
        self.assertTrue(sim_spec["use_sim_clock"])
        self.assertFalse(sim_spec["allow_soft_epoch_reset"])

    def test_ac2_hardware_workbench_proxy_and_environment_projection(self):
        handler = SimpleNamespace(observer=SimpleNamespace(environment="hardware"))
        with patch.dict(os.environ, {"EDGE_SURVEY_URL": "http://127.0.0.1:8139"}, clear=False):
            os.environ.pop("EDGE_ALLOW_HARDWARE_SURVEY", None)
            self.assertIsNone(exploration_mission._deployment(handler))

        with patch.dict(
            os.environ,
            {"EDGE_SURVEY_URL": "http://127.0.0.1:8139", "EDGE_ALLOW_HARDWARE_SURVEY": "1"},
            clear=False,
        ):
            endpoint = exploration_mission._deployment(handler)
            self.assertIsNotNone(endpoint)
            self.assertEqual(endpoint.hostname, "127.0.0.1")
            self.assertEqual(endpoint.port, 8139)

            with patch.dict(os.environ, {"EDGE_CONSOLE_OBSERVE_ONLY": "1"}, clear=False):
                self.assertIsNone(exploration_mission._deployment(handler, write=True))

        js_src = (ROOT / "console" / "web" / "exploration-mission.js").read_text(encoding="utf-8")
        self.assertIn("environment === 'hardware'", js_src)
        self.assertIn("实车在线", js_src)

    def test_ac3_mapless_roam_rolling_navigation_and_semantic_boundary(self):
        self.assertEqual(_parse_local_xy_query("局部坐标 (3.2, -1.5)"), (3.2, -1.5))
        self.assertEqual(_parse_local_xy_query("(2.0, 0.5)"), (2.0, 0.5))
        self.assertIsNone(_parse_local_xy_query("302会议室"))

        cells = [0] * (40 * 40)
        origin_lla = [31.280000, 121.500000, 5.0]
        snap = {
            "stamp": 1_732_000_000_000_000_000,
            "grid": {
                "frame": "odom",
                "width": 40,
                "height": 40,
                "resolution": 0.25,
                "origin": [-5.0, -5.0, 0.0],
                "cells": cells,
            },
            "pose": {"x": 0.0, "y": 0.0, "yaw": 0.0, "frame": "odom", "child_frame": "base_foot", "speed": 0.0, "yaw_rate": 0.0},
            "scan_m": 4.5,
            "scan_stamp_ns": 1_732_000_000_000_000_000,
            "pose_stamp_ns": 1_732_000_000_000_000_000,
            "base_tracking": {
                "tracking_frame": "odom",
                "robot_base_frame": "base_foot",
                "odom_epoch": "epoch-1",
                "odom_boot_id": "boot-1",
                "tracking_source_gid": "gid-track-01",
                "status_gid": "gid-status-01",
                "stamp_ns": 1_732_000_000_000_000_000,
            },
            "localization": {
                "aligned": True,
                "global_frame": "map",
                "localization_source_gid": "gid-loc-01",
                "tracking_frame": "odom",
                "robot_base_frame": "base_foot",
                "odom_epoch": "epoch-1",
                "odom_boot_id": "boot-1",
                "tracking_source_gid": "gid-track-01",
                "tracking_stamp_ns": 1_732_000_000_000_000_000,
                "enu_origin": origin_lla,
                "t_map_odom": [0.0, 0.0, 0.0],
            },
            "local_observation": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            reg_dir = Path(tmp) / "runtime"
            reg_dir.mkdir()
            config = {
                "environment": "hardware",
                "robot_id": "lingao-orin-nx",
                "calibration_id": "cal.rev.test1234",
                "radius": 0.28,
                "clearance_margin_m": 0.35,
                "max_step": 0.65,
                "execution_mode": "continuous_path",
                "locomotion_profile": "lingao_wheeled",
                "allow_live_window": True,
                "allow_mapless_navigation": True,
                "max_goals": 12,
                "max_refocus": 1,
                "timeout_s": 300,
                "navigation_map_id": "hardware-field-survey",
                "enu_origin": origin_lla,
                "area": {"aliases": ["当前试验区"], "bounds": [-10.0, -10.0, 10.0, 10.0]},
                "annotations": [],
            }
            rover = _StubRover(snap)
            survey = Survey(rover, config, str(Path(tmp) / "sessions.json"), reg_dir, "http://127.0.0.1:8090")
            shown = survey.show()
            self.assertEqual(shown["environment"], "hardware")
            self.assertEqual(shown["area"], "当前试验区")

            # 1) Unseen semantic place in mapless mode triggers clean boundary diagnosis instead of cryptic error
            row_sem = survey.create(
                "task-sem",
                "task-sem/step/1",
                "前往302会议室",
                {"task_id": "task-sem", "parent_event_id": "ev1"},
                "navigate",
                "302会议室",
                "6",
                planner_source="local",
            )
            ok_sem = survey._resolve_mapless_live_goal(row_sem, snap)
            self.assertFalse(ok_sem)
            self.assertEqual(row_sem["status"], "BLOCKED")
            self.assertEqual(row_sem["diagnosis_override"]["boundary_kind"], "mapless_semantic_unknown")

            # 2) GNSS coordinate in mapless mode resolves directly onto live rolling grid (ROAM satellite/GPS style!)
            lat_t, lon_t, _ = enu_to_lla(2.5, 1.0, 5.0, origin_lla)
            row_gps = survey.create(
                "task-gps",
                "task-gps/step/1",
                f"前往经纬度: {lat_t:.7f}, {lon_t:.7f}",
                {"task_id": "task-gps", "parent_event_id": "ev2"},
                "navigate",
                f"经纬度: {lat_t:.7f}, {lon_t:.7f}",
                "6",
                planner_source="local",
            )
            ok_gps = survey._resolve_mapless_live_goal(row_gps, snap)
            self.assertTrue(ok_gps)
            self.assertTrue(row_gps["mapless_live"])
            self.assertEqual(row_gps["map_ref"]["id"], "live-rolling-window")
            self.assertAlmostEqual(row_gps["goal"][0], 2.5, places=1)
            self.assertAlmostEqual(row_gps["goal"][1], 1.0, places=1)

    def test_ac4_pointcloud2_dual_mid360_scan_fusion_and_ros_graph_inspector(self):
        # Pack synthetic PointCloud2 with x, y, z float32 (datatype=7)
        pts_in = [(1.5, 0.0, 0.95), (2.2, 0.3, 1.35)]
        buf = b"".join(struct.pack("<ffff", x, y, z, 10.0) for x, y, z in pts_in)
        unpacked = unpack_pointcloud2_xyz(
            buf,
            point_step=16,
            fields=[("x", 0, 7), ("y", 4, 7), ("z", 8, 7), ("intensity", 12, 7)],
        )
        self.assertEqual(len(unpacked), 2)
        self.assertAlmostEqual(unpacked[0][0], 1.5, places=4)

        # Rear obstacle at 1.2m behind rear_mid360 (which faces 180 deg backward at z=0.25m)
        rear_pts = [(1.0, 0.0, 0.0)]
        ranges = fuse_asymmetric_lidars_to_scan(unpacked, rear_pts, num_bins=360)
        self.assertEqual(len(ranges), 360)
        self.assertLess(min(ranges), 2.0)

        aligner = SingleAntennaRtkAligner((31.28, 121.50, 5.0))
        status = build_localization_status_payload(
            aligner,
            stamp_ns=123456789,
            front_fresh=True,
            d435_fresh=True,
            rear_fresh=True,
            slam_backend="fast_livo2",
        )
        self.assertEqual(status["slam_backend"], "fast_livo2")

        # QoS RxO rules & SLAM-agnostic ROS graph readiness
        ok_qos, _ = qos_compatible("RELIABLE", "TRANSIENT_LOCAL", "RELIABLE", "TRANSIENT_LOCAL")
        self.assertTrue(ok_qos)
        bad_qos, reason = qos_compatible("BEST_EFFORT", "VOLATILE", "RELIABLE", "VOLATILE")
        self.assertFalse(bad_qos)
        self.assertIn("reliability_mismatch", reason)

        manifest = load_embodiment_manifest(ROOT / "ros_adapter" / "manifests" / "lingao_orin_nx_wheeled.json")
        healthy_graph = {
            "nodes": ["/laserMapping", "/edge_gateway", "/edge_adapter_wheeled", "/edge_perception"],
            "topics": {
                "/odom": {
                    "publisher_count": 1,
                    "subscription_count": 2,
                    "publishers": [{"node_name": "laserMapping", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                    "subscriptions": [{"node_name": "edge_adapter_wheeled", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                },
                "/scan": {
                    "publisher_count": 1,
                    "subscription_count": 2,
                    "publishers": [{"node_name": "edge_rtk_livo_bridge", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                    "subscriptions": [{"node_name": "edge_gateway", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                },
                "/edge/perception/map": {
                    "publisher_count": 1,
                    "subscription_count": 1,
                    "publishers": [{"node_name": "edge_perception", "reliability": "RELIABLE", "durability": "TRANSIENT_LOCAL"}],
                    "subscriptions": [{"node_name": "survey_session", "reliability": "RELIABLE", "durability": "TRANSIENT_LOCAL"}],
                },
                "/cmd_vel": {
                    "publisher_count": 1,
                    "subscription_count": 1,
                    "publishers": [{"node_name": "edge_adapter_wheeled", "reliability": "RELIABLE", "durability": "VOLATILE"}],
                    "subscriptions": [{"node_name": "lingao_base", "reliability": "RELIABLE", "durability": "VOLATILE"}],
                },
            },
        }
        report = evaluate_ros_graph_readiness(healthy_graph, manifest=manifest)
        self.assertTrue(report["ready"], report["issues"])
        semantic_topic = "/site/observations"
        self.assertEqual(report["readiness_scope"], "ros_graph")
        for count, types, ready in ((0, [], False), (2, ["std_msgs/msg/String"], False),
                                    (1, ["sensor_msgs/msg/Image"], False), (1, ["std_msgs/msg/String"], True)):
            topics = dict(healthy_graph["topics"], **{semantic_topic: {"publisher_count": count, "types": types}})
            required = evaluate_ros_graph_readiness(dict(healthy_graph, topics=topics), manifest=manifest,
                                                    require_semantic_topic=semantic_topic)
            self.assertEqual(required["ready"], ready, required)
            self.assertEqual(required["topic_checks"]["semantic_observation"]["publisher_count"], count)
        self.assertEqual(report["slam_backend"]["backend"], "fast_livo2")

        # Swap SLAM node to rtabmap without changing anything else -> still ready, SLAM-agnostic!
        rtab_slam = detect_active_slam_backend(["/rtabmap", "/rgbd_odometry"], healthy_graph["topics"])
        self.assertEqual(rtab_slam["backend"], "rtabmap")

        # Inject QoS durability mismatch on /edge/perception/map -> flagged as blocking error
        broken_graph = json.loads(json.dumps(healthy_graph))
        broken_graph["topics"]["/edge/perception/map"]["publishers"][0]["durability"] = "VOLATILE"
        bad_report = evaluate_ros_graph_readiness(broken_graph, manifest=manifest)
        self.assertFalse(bad_report["ready"])
        self.assertTrue(any(i["category"] == "qos_mismatch" for i in bad_report["issues"]))

    def test_ac5_hardware_compose_and_release_projection_completeness(self):
        hw_compose = (ROOT / "compose.hardware.yaml").read_text(encoding="utf-8")
        self.assertIn("libjson-c-dev", hw_compose)
        self.assertIn("COPY src/edge_gateway src/edge_gateway", hw_compose)
        self.assertIn("COPY ros_adapter ros_adapter", hw_compose)
        self.assertIn("COPY model_provider model_provider", hw_compose)

        self.assertIn("src/edge_gateway/", release_robot.DIRS)
        self.assertIn("ros_adapter/", release_robot.DIRS)
        self.assertIn("capabilities/hardware-autonomy/", release_robot.DIRS)
        self.assertIn("compose/hardware-autonomy.yaml", release_robot.FILES)

        # Verify all loopback descriptors in capabilities/hardware-autonomy use 127.0.0.1 (no Docker bridge DNS!)
        cap_dir = ROOT / "capabilities" / "hardware-autonomy"
        json_files = list((cap_dir / "tools").glob("*.json")) + list((cap_dir / "runtime").glob("*.json"))
        self.assertGreaterEqual(len(json_files), 11)
        for jf in json_files:
            data = json.loads(jf.read_text(encoding="utf-8"))
            self.assertTrue(
                data["endpoint"].startswith("http://127.0.0.1:"),
                f"{jf.name} must bind loopback on host network, got {data['endpoint']}",
            )
        from edge_contracts.service_directory import ServiceSnapshot

        runtime_snap = ServiceSnapshot(cap_dir / "runtime")
        self.assertEqual(runtime_snap.invalid, [], f"Invalid hardware runtime descriptors: {runtime_snap.invalid}")
        self.assertGreaterEqual(len(runtime_snap.entries), 9)

    def test_ac7_slam_adapter_lifecycle_manifests_and_service_tf_graph_probe(self):
        builtins = load_builtin_slam_manifests()
        self.assertTrue({"fast_livo2", "lio_sam", "rtabmap", "slam_toolbox", "wheel_imu_local"} <= set(builtins))

        # Swap backends uniformly through create_slam_adapter without changing client logic
        reset_calls = []

        def _fake_reset(srv, reason):
            reset_calls.append((srv, reason))
            return True, 1_732_000_005_000_000_000, "reset_ok"

        for backend_id in ("fast_livo2", "rtabmap", "slam_toolbox", "wheel_imu_local"):
            adapter = create_slam_adapter(backend_id, reset_callback=_fake_reset)
            self.assertEqual(adapter.start(), SlamLifecycleState.INITIALIZING)
            sample = SlamOdometrySample(
                stamp_ns=1_732_000_000_000_000_000,
                monotonic_s=50.0,
                x_m=1.2,
                y_m=-0.4,
                z_m=0.0,
                yaw_rad=0.25,
                frame_id="camera_init" if backend_id == "fast_livo2" else "odom",
                child_frame_id="aft_mapped" if backend_id == "fast_livo2" else "base_link",
            )
            norm = adapter.ingest_odometry(sample, global_aligned=False)
            self.assertIsNotNone(norm)
            self.assertEqual(adapter.state, SlamLifecycleState.TRACKING_LOCAL)
            snap = adapter.health_snapshot(now_s=50.1)
            self.assertTrue(snap["odometry_fresh"])
            self.assertEqual(snap["backend_id"], backend_id)

            # Degrade on > timeout (1.8s > 1.5s/1.2s), lose tracking on > 2x timeout (3.5s)
            self.assertEqual(adapter.step_watchdog(now_s=51.8), SlamLifecycleState.DEGRADED)
            self.assertEqual(adapter.step_watchdog(now_s=53.5), SlamLifecycleState.LOST)
            receipt = adapter.reset_mapping("test_reinit")
            self.assertTrue(receipt.accepted)
            self.assertEqual(adapter.state, SlamLifecycleState.INITIALIZING)

        self.assertTrue(any(srv == "/rtabmap/reset" for srv, _ in reset_calls))

        # Service + TF inspection + legacy mode normalization
        self.assertEqual(normalize_localization_mode("INDOOR_LIVO_HOLD"), "INDOOR_ODOM_HOLD")
        self.assertEqual(normalize_localization_mode("INDOOR_ODOM_HOLD"), "INDOOR_ODOM_HOLD")
        self.assertIs(livo_map_builder.build_semantic_map_from_livo_points, build_semantic_map_from_point_cloud)
        self.assertIs(rtk_livo_bridge.fuse_asymmetric_lidars_to_scan, fuse_asymmetric_lidars_to_scan)

        manifest = load_embodiment_manifest(ROOT / "ros_adapter" / "manifests" / "lingao_orin_nx_wheeled.json")
        graph_with_services = {
            "nodes": ["/rtabmap", "/edge_gateway", "/edge_adapter_wheeled", "/edge_perception"],
            "topics": {
                "/odom": {
                    "publisher_count": 1,
                    "subscription_count": 2,
                    "publishers": [{"node_name": "rtabmap", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                    "subscriptions": [{"node_name": "edge_adapter_wheeled", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                },
                "/scan": {
                    "publisher_count": 1,
                    "subscription_count": 2,
                    "publishers": [{"node_name": "edge_slam_gnss_bridge", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                    "subscriptions": [{"node_name": "edge_gateway", "reliability": "BEST_EFFORT", "durability": "VOLATILE"}],
                },
                "/edge/perception/map": {
                    "publisher_count": 1,
                    "subscription_count": 1,
                    "publishers": [{"node_name": "edge_perception", "reliability": "RELIABLE", "durability": "TRANSIENT_LOCAL"}],
                    "subscriptions": [{"node_name": "survey_session", "reliability": "RELIABLE", "durability": "TRANSIENT_LOCAL"}],
                },
                "/cmd_vel": {
                    "publisher_count": 1,
                    "subscription_count": 1,
                    "publishers": [{"node_name": "edge_adapter_wheeled", "reliability": "RELIABLE", "durability": "VOLATILE"}],
                    "subscriptions": [{"node_name": "lingao_base", "reliability": "RELIABLE", "durability": "VOLATILE"}],
                },
                "/tf": {"publisher_count": 1, "subscription_count": 1, "publishers": [], "subscriptions": []},
            },
            "services": {"/edge/submit_path": ["edge_interfaces/srv/SubmitMission"], "/rtabmap/reset": ["std_srvs/srv/Empty"]},
            "tf_links": [("map", "odom"), ("odom", "base_link")],
            "localization_status": {"mode": "INDOOR_LIVO_HOLD"},
        }
        report = evaluate_ros_graph_readiness(graph_with_services, manifest=manifest, require_tf=True)
        self.assertTrue(report["ready"], report["issues"])
        self.assertEqual(report["slam_adapter"]["backend_id"], "rtabmap")
        self.assertEqual(report["localization_status"]["mode"], "INDOOR_ODOM_HOLD")
        self.assertEqual(report["service_checks"]["missing"], [])
        self.assertIn("odom->base_link", report["tf_checks"]["observed_edges"])

    def test_ac8_lingao_humble_dds_mux_chain_cpp_bounds_and_custommsg_compatibility(self):
        # 1. Verify Livox CustomMsg (hasattr(msg, 'points')) extraction alongside PointCloud2
        custom_msg = SimpleNamespace(
            points=[
                SimpleNamespace(x=1.4, y=0.2, z=0.35),
                SimpleNamespace(x=float("nan"), y=0.0, z=0.0),
                SimpleNamespace(x=2.1, y=-0.1, z=0.40),
            ]
        )
        extracted = extract_cloud_message_xyz(custom_msg)
        self.assertEqual(len(extracted), 2)
        self.assertAlmostEqual(extracted[0][0], 1.4, places=4)

        # 2. Verify hardware-autonomy.yaml preserves LingAo /cmd_vel -> vehicle_mode_mux -> vehicle_web_remote chain
        hw_auto = (ROOT / "compose" / "hardware-autonomy.yaml").read_text(encoding="utf-8")
        self.assertIn("ROS_LOCALHOST_ONLY: ${EDGE_ROS_LOCALHOST_ONLY:-1}", hw_auto)
        self.assertIn("${EDGE_SAFE_CMD_TOPIC:-/cmd_vel}", hw_auto)
        self.assertIn("${EDGE_STOP_TOPIC:-/stop_cmd_vel}", hw_auto)
        self.assertIn("base_frame_id:=${EDGE_BASE_FRAME:-base_foot}", hw_auto)

        # 3. Verify compose.hardware.yaml & entrypoint.sh support EDGE_ROS_DISTRO=humble for Ubuntu 22.04 Orin NX
        hw_base = (ROOT / "compose.hardware.yaml").read_text(encoding="utf-8")
        self.assertIn("ROS_DISTRO: ${EDGE_ROS_DISTRO:-jazzy}", hw_base)
        entrypoint = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn("/opt/ros/humble/setup.bash", entrypoint)

        # 4. Verify C++ core & gateway parameterize site_bounds_xyxy_m & base_frame_id
        nav_site_hpp = (ROOT / "src" / "edge_interfaces" / "include" / "edge_interfaces" / "navigation_site.hpp").read_text(encoding="utf-8")
        core_cpp = (ROOT / "src" / "edge_core" / "src" / "core_node.cpp").read_text(encoding="utf-8")
        gw_cpp = (ROOT / "src" / "edge_gateway" / "src" / "edge_gateway_node.cpp").read_text(encoding="utf-8")
        self.assertIn('"site_bounds_xyxy_m"', nav_site_hpp)
        self.assertIn("NavigationSite::load", core_cpp)
        self.assertIn('"/edge/submit_path"', core_cpp)
        self.assertIn("NavigationSite::load", gw_cpp)
        self.assertIn('"base_frame_id"', gw_cpp)

    def test_ac10_cpp_perception_package_wiring_and_version_parity(self):
        import xml.etree.ElementTree as ET

        versions = {}
        for pkg_xml in (ROOT / "src").glob("*/package.xml"):
            tree = ET.parse(pkg_xml)
            versions[pkg_xml.parent.name] = tree.findtext("version")
        self.assertIn("edge_perception_cpp", versions)
        self.assertEqual(len(set(versions.values())), 1, f"Mismatched src/**/package.xml versions: {versions}")

        hw_compose = (ROOT / "compose.hardware.yaml").read_text(encoding="utf-8")
        dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
        hw_auto = (ROOT / "compose" / "hardware-autonomy.yaml").read_text(encoding="utf-8")
        self.assertIn("COPY src/edge_perception_cpp src/edge_perception_cpp", hw_compose)
        self.assertIn("COPY src/edge_perception_cpp src/edge_perception_cpp", dockerfile)
        self.assertIn("edge_perception_cpp", hw_auto)
        self.assertIn("--external-scan-fusion", hw_auto)
        self.assertIn("src/edge_perception_cpp/", release_robot.DIRS)

        aligner = SingleAntennaRtkAligner((22.5988, 113.9984, 18.5))
        payload = build_localization_status_payload(
            aligner,
            stamp_ns=1_796_012_000_000_000_000,
            front_fresh=True,
            d435_fresh=True,
            rear_fresh=True,
            active_scan_sources=("front_mid360", "rear_mid360", "d435_depth"),
            perception_engine="cpp_O3",
        )
        self.assertEqual(payload["perception_engine"], "cpp_O3")
        self.assertEqual(payload["active_scan_sources"], ["front_mid360", "rear_mid360", "d435_depth"])


if __name__ == "__main__":
    unittest.main()
