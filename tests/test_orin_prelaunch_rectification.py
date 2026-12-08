"""Pre-launch Orin NX field rectification regression suite (SDD-085 / SDD-090 P1-1..P1-4)."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.field_braking_witness import evaluate_field_braking_witness
from analysis.orin_benchmark_gate import evaluate_artifact_files, evaluate_orin_benchmark
from exploration.survey_providers import MapStore
from exploration.survey_semantic import assess_scene_graph
from perception.semantic_local_bridge import (
    NullVisualBackend,
    OfflineFacilitySignBackend,
    SemanticObservationRouter,
)
from ros_adapter.graph_inspector import evaluate_ros_graph_readiness
from scripts.orin_nx_board_benchmark import classify_http_outcome, run_concurrent_probes


def _sha(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


class TestOrinPrelaunchRectification(unittest.TestCase):
    def test_p12_task_sensor_matrix_separates_known_map_gnss_and_visual_discovery(self) -> None:
        base_topics = {
            "/edge/perception/pose": {"publisher_count": 1, "types": ["nav_msgs/msg/Odometry"], "publishers": [], "subscriptions": []},
            "/scan": {"publisher_count": 1, "types": ["sensor_msgs/msg/LaserScan"], "publishers": [], "subscriptions": []},
            "/edge/perception/map": {
                "publisher_count": 1,
                "types": ["nav_msgs/msg/OccupancyGrid"],
                "publishers": [{"node_name": "edge_perception", "reliability": "RELIABLE", "durability": "TRANSIENT_LOCAL"}],
                "subscriptions": [],
            },
            "/cmd_vel": {"publisher_count": 1, "subscription_count": 1, "publishers": [], "subscriptions": []},
        }
        # 1. Known-map site WITHOUT GNSS and WITHOUT live camera/visual semantic detector:
        report = evaluate_ros_graph_readiness({"nodes": ["/edge_perception"], "topics": base_topics})
        tr = report["task_readiness"]
        self.assertTrue(tr["known_map_read_query"]["ready"])
        self.assertTrue(tr["known_map_navigation"]["ready"])
        self.assertIn("gnss", tr["known_map_navigation"]["not_required_sensors"])
        self.assertIn("live_visual_detector", tr["known_map_navigation"]["not_required_sensors"])
        self.assertFalse(tr["gnss_wgs84_query"]["ready"])
        self.assertEqual(tr["gnss_wgs84_query"]["fallback_when_unavailable"], "sourced_local_pose_with_explicit_frame")
        self.assertFalse(tr["live_visual_facility_discovery"]["ready"])
        self.assertEqual(tr["live_visual_facility_discovery"]["fallback_when_unavailable"], "unmapped_candidates_only")
        self.assertIn("unique_semantic_observation_provider", tr["live_visual_facility_discovery"]["missing"])

        # 2. Unaligned odom/map transform blocks known-map read & navigation:
        unaligned = evaluate_ros_graph_readiness({
            "nodes": ["/edge_perception"],
            "topics": base_topics,
            "localization_status": {"mode": "odom_only", "aligned": False, "gnss_valid": False},
        })
        self.assertFalse(unaligned["task_readiness"]["known_map_read_query"]["ready"])
        self.assertIn("odom_map_alignment", unaligned["task_readiness"]["known_map_read_query"]["missing"])
        self.assertFalse(unaligned["task_readiness"]["known_map_navigation"]["ready"])
        self.assertIn("odom_map_alignment", unaligned["task_readiness"]["known_map_navigation"]["missing"])

        # 3. Full site WITH GNSS fix + camera RGB/Depth/Info + unique semantic observation publisher:
        full_topics = {
            **base_topics,
            "/rtk/gngga": {"publisher_count": 1, "types": ["std_msgs/msg/String"], "publishers": [], "subscriptions": []},
            "/camera/camera/color/image_raw": {"publisher_count": 1, "types": ["sensor_msgs/msg/Image"], "publishers": [], "subscriptions": []},
            "/camera/camera/aligned_depth_to_color/image_raw": {"publisher_count": 1, "types": ["sensor_msgs/msg/Image"], "publishers": [], "subscriptions": []},
            "/camera/camera/color/camera_info": {"publisher_count": 1, "types": ["sensor_msgs/msg/CameraInfo"], "publishers": [], "subscriptions": []},
            "/edge/semantic/observation": {"publisher_count": 1, "types": ["std_msgs/msg/String"], "publishers": [], "subscriptions": []},
        }
        full_report = evaluate_ros_graph_readiness({
            "nodes": ["/edge_perception"],
            "topics": full_topics,
            "localization_status": {"mode": "livo_rtk_fused", "aligned": True, "fix_quality": 4},
        })
        for cls_name in ("known_map_read_query", "known_map_navigation", "gnss_wgs84_query", "live_visual_facility_discovery"):
            self.assertTrue(full_report["task_readiness"][cls_name]["ready"], cls_name)

    def test_p12_existing_map_vs_visual_discovery_provenance_and_unmapped_candidate_guard(self) -> None:
        # Default stack uses NullVisualBackend -> produces zero facility discoveries.
        self.assertEqual(NullVisualBackend().detect({"stamp_s": 10.0, "image_sha256": _sha("x")}, (0.0, 0.0, 0.0), 10.0), [])

        # Visual facility discovery provenance trace: image_sha256 + stamp_s -> multi-view -> entity_id + map_id + map_revision
        backend = OfflineFacilitySignBackend(tag_catalog={
            "FH-07": {"label": "7号消防栓", "category": "fire_hydrant", "ocr_text": "FH-07", "zone_label": "西侧走廊"}
        })
        router = SemanticObservationRouter(frame="odom", visual_backend=backend)
        intr = {"fx": 600.0, "fy": 600.0, "cx": 320.0, "cy": 240.0}
        ext = {"tx": 0.20, "ty": 0.0, "yaw": 0.0}

        # Missing image_sha256 -> rejected (cannot promote to global map)
        no_sha_out = router.process_viz_shm_snapshot(
            {"stamp_s": 20.0, "camera_intrinsics": intr, "extrinsic_base_cam": ext,
             "fiducial_detections": [{"tag_id": "FH-07", "pixel_uv": [320.0, 240.0], "depth_m": 1.8, "confidence": 0.95}]},
            robot_pose=(0.0, 0.0, 0.0),
            stamp_s=20.05,
        )
        self.assertEqual(no_sha_out["global_observations"], [])

        # View 1 alone -> remains proposed/unmapped candidate (never confirmed!)
        img1 = _sha("cam-frame-1")
        out1 = router.process_viz_shm_snapshot(
            {"stamp_s": 21.0, "image_sha256": img1, "camera_intrinsics": intr, "extrinsic_base_cam": ext,
             "fiducial_detections": [{"tag_id": "FH-07", "pixel_uv": [320.0, 240.0], "depth_m": 2.0, "confidence": 0.95}]},
            robot_pose=(0.0, 0.0, 0.0),
            stamp_s=21.05,
        )
        self.assertEqual(len(out1["global_observations"]), 1)
        obs1 = {**out1["global_observations"][0], "pose": [0.0, 0.0, 0.0], "source_id": "d435_rgb"}
        grid = {"frame": "odom", "resolution": 0.5, "origin": [-5.0, -5.0, 0.0], "width": 20, "height": 20, "cells": [0] * 400}

        single_view = assess_scene_graph({
            "map_id": "corridor-a",
            "frame": "odom",
            "grid": grid,
            "footprint_radius": 0.22,
            "pose": [0.0, 0.0],
            "observations": [obs1],
        })
        self.assertEqual(len(single_view["candidates"]), 1)
        self.assertNotEqual(single_view["candidates"][0]["state"], "confirmed")

        # Attempting to force single-view candidate as confirmed into MapStore MUST be rejected
        with tempfile.TemporaryDirectory() as tmp:
            store = MapStore(tmp)
            forged = {**single_view["candidates"][0], "state": "confirmed", "entrance_pose": [1.0, 0.0, 0.0]}
            with self.assertRaisesRegex(ValueError, "confirmed_marker_evidence_invalid"):
                store.publish({
                    "map_id": "corridor-a", "operation_id": "pub-forged", "robot_id": "orin-1",
                    "calibration_id": "cal-1", "stamp_ns": 21000000000, "state": "published",
                    "reason": "test", "grid": grid, "semantic": [forged],
                })

            # View 2 from a distinct pose & distinct image_sha256 -> multi-view confirmed & published
            img2 = _sha("cam-frame-2")
            out2 = router.process_viz_shm_snapshot(
                {"stamp_s": 22.0, "image_sha256": img2, "camera_intrinsics": intr, "extrinsic_base_cam": ext,
                 "fiducial_detections": [{"tag_id": "FH-07", "pixel_uv": [320.0, 240.0], "depth_m": 1.6, "confidence": 0.96}]},
                robot_pose=(0.4, 0.0, 0.0),
                stamp_s=22.05,
            )
            obs2 = {**out2["global_observations"][0], "pose": [0.4, 0.0, 0.0], "source_id": "d435_rgb"}
            multi_view = assess_scene_graph({
                "map_id": "corridor-a",
                "frame": "odom",
                "grid": grid,
                "footprint_radius": 0.22,
                "pose": [0.4, 0.0],
                "observations": [obs1, obs2],
            })
            confirmed = [c for c in multi_view["candidates"] if c.get("state") == "confirmed"]
            self.assertEqual(len(confirmed), 1)
            published = store.publish({
                "map_id": "corridor-a", "operation_id": "pub-valid", "robot_id": "orin-1",
                "calibration_id": "cal-1", "stamp_ns": 22000000000, "state": "published",
                "reason": "multi_view_confirmed", "grid": grid, "semantic": confirmed,
            })
            ref = published["map_ref"]
            self.assertEqual(ref["id"], "corridor-a")
            self.assertEqual(len(ref["revision"]), 64)
            loaded = store.load({"map_id": "corridor-a", "revision": ref["revision"]})
            marker = loaded["semantic"][0]
            self.assertEqual(marker["entity_id"], confirmed[0]["entity_id"])
            self.assertEqual({o["image_sha256"] for o in marker["observations"]}, {img1, img2})

    def test_p13_field_braking_witness_auditor_accepts_valid_and_rejects_all_5_counterexamples(self) -> None:
        valid = {
            "attended_hardware": {"motion_authorized": True, "physical_estop_ready": True, "operator_present": True},
            "task_id": "live-brake-01",
            "operation_id": "live-brake-01/step/1",
            "motion_operation_id": "live-brake-01/step/1/leg/1",
            "pause_requested_stamp_ns": 100_000_000_000,
            "dispatch_stopped_stamp_ns": 100_050_000_000,
            "control_authority": {"fresh": True, "released": True, "active_operation": ""},
            "odom_at_stop": {"fresh": True, "v_mps": 0.002, "w_radps": 0.004, "stamp_ns": 100_350_000_000},
            "projection_stale": False,
            "gateway_stop_witness": {
                "source": "edge.gateway",
                "verified": True,
                "task_id": "live-brake-01",
                "tool_operation_id": "live-brake-01/step/1",
                "operation_id": "live-brake-01/step/1/leg/1",
                "gateway_operation_id": "live-brake-01/step/1/leg/1/waypoint/1",
                "stamp_ns": "100360000000",
                "quiet_samples": 14,
            },
            "braking_distance_m": 0.09,
            "resume_arrival": {
                "task_id": "live-brake-01",
                "operation_id": "live-brake-01/step/1",
                "final_state": "SUCCEEDED",
                "terminal_verified": True,
                "position_error_m": 0.05,
            },
        }
        ok_res = evaluate_field_braking_witness(valid)
        self.assertTrue(ok_res["passed"], ok_res)

        # Counterexample 1: single-frame v=0,w=0 (quiet_samples=1)
        c1 = json.loads(json.dumps(valid))
        c1["gateway_stop_witness"]["quiet_samples"] = 1
        r1 = evaluate_field_braking_witness(c1)
        self.assertFalse(r1["passed"])
        self.assertIn("insufficient_quiet_samples_single_frame_rejected", r1["failures"])

        # Counterexample 2: missing angular velocity w
        c2 = json.loads(json.dumps(valid))
        c2["odom_at_stop"]["w_radps"] = None
        r2 = evaluate_field_braking_witness(c2)
        self.assertFalse(r2["passed"])
        self.assertIn("missing_angular_velocity", r2["failures"])

        # Counterexample 3: stale odometry
        c3 = json.loads(json.dumps(valid))
        c3["odom_at_stop"]["fresh"] = False
        r3 = evaluate_field_braking_witness(c3)
        self.assertFalse(r3["passed"])
        self.assertIn("stale_odometry", r3["failures"])

        # Counterexample 4: control authority still occupied
        c4 = json.loads(json.dumps(valid))
        c4["control_authority"]["active_operation"] = "live-brake-01/step/1/leg/1/waypoint/1"
        r4 = evaluate_field_braking_witness(c4)
        self.assertFalse(r4["passed"])
        self.assertIn("control_authority_still_occupied_or_stale", r4["failures"])

        # Counterexample 5: old/pre-pause receipt arrives late
        c5 = json.loads(json.dumps(valid))
        c5["gateway_stop_witness"]["stamp_ns"] = "99000000000"
        r5 = evaluate_field_braking_witness(c5)
        self.assertFalse(r5["passed"])
        self.assertIn("late_or_pre_pause_witness_receipt", r5["failures"])

    def test_p14_orin_benchmark_gate_3stage_scan_and_strict_error_classification(self) -> None:
        base_path = ROOT / "artifacts/verification/sdd085-orin-nx-live-optimization-20261207/baseline-before.json"
        cand_path = ROOT / "artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json"
        hist = evaluate_artifact_files(base_path, cand_path)
        self.assertEqual(hist["overall_verdict"], "FAIL")
        self.assertEqual(hist["gates"]["scan_rate_hz"]["bottleneck_stage"], "unobserved_raw_upstream_matched_filtered")
        self.assertEqual(hist["gates"]["workload_error_accounting"]["status"], "FAIL")

        base_doc = json.loads(base_path.read_text(encoding="utf-8-sig"))
        cand = json.loads(cand_path.read_text(encoding="utf-8-sig"))
        cand["idle_steady_state"]["mean_edge_cpu_pct"] = 90.0

        # 3-stage scan bottleneck attribution
        for raw_hz, filt_hz, scan_hz, expected_stage in (
            (5.0, 4.98, 4.98, "upstream_driver"),
            (200.0, 4.98, 4.98, "coalesce_or_filter"),
            (10.0, 10.0, 4.98, "scan_fusion"),
            (200.0, 9.95, 9.95, "none"),
        ):
            c = json.loads(json.dumps(cand))
            c["topic_audit"]["raw_lidar_hz"] = raw_hz
            c["topic_audit"]["rates_hz"]["/livox/front_filt"] = filt_hz
            c["topic_audit"]["rates_hz"]["/scan"] = scan_hz
            c["active_workload"]["counters"]["errors"] = 0
            ev = evaluate_orin_benchmark(base_doc, c)
            self.assertEqual(ev["gates"]["scan_rate_hz"]["bottleneck_stage"], expected_stage)

        # Strict error severity: real failures (timeouts/503/5xx) MUST FAIL even when classified!
        c_real_fail = json.loads(json.dumps(cand))
        c_real_fail["active_workload"]["counters"]["errors"] = 5
        c_real_fail["active_workload"]["error_breakdown"] = {"timeout": 3, "http_503_backpressure": 2}
        ev_fail = evaluate_orin_benchmark(base_doc, c_real_fail)
        self.assertEqual(ev_fail["gates"]["workload_error_accounting"]["status"], "FAIL")
        self.assertEqual(ev_fail["gates"]["workload_error_accounting"]["real_failure_count"], 5)

        # Only expected_refusal -> PARTIAL with real_failure_count == 0
        c_refusal_only = json.loads(json.dumps(cand))
        c_refusal_only["active_workload"]["counters"]["errors"] = 4
        c_refusal_only["active_workload"]["error_breakdown"] = {"expected_refusal": 4}
        ev_ref = evaluate_orin_benchmark(base_doc, c_refusal_only)
        self.assertEqual(ev_ref["gates"]["workload_error_accounting"]["status"], "PARTIAL")
        self.assertEqual(ev_ref["gates"]["workload_error_accounting"]["real_failure_count"], 0)
        self.assertEqual(ev_ref["gates"]["workload_error_accounting"]["expected_refusal_count"], 4)

    def test_p14_board_benchmark_cli_classifies_live_loopback_outcomes_and_cpp_coalesce_gate_wired(self) -> None:
        class MockHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/ok":
                    raw = b'{"status":"ok"}'
                    self.send_response(200)
                elif self.path == "/busy":
                    raw = b'{"error":"busy","retryable":true}'
                    self.send_response(503)
                elif self.path == "/crash":
                    raw = b'{"error":"boom"}'
                    self.send_response(500)
                else:
                    raw = b'{"code":"planner.arrival_status_unknown"}'
                    self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            res = run_concurrent_probes([
                {"name": "ok_ep", "url": f"{base}/ok"},
                {"name": "ok_ep", "url": f"{base}/ok"},
                {"name": "refuse_ep", "url": f"{base}/refuse", "expect_refusal": True},
                {"name": "busy_ep", "url": f"{base}/busy"},
                {"name": "crash_ep", "url": f"{base}/crash"},
            ], concurrency=2, timeout_s=2.0)
            self.assertEqual(res["counters"]["ok_ep"], 2)
            self.assertEqual(res["counters"]["errors"], 3)
            self.assertEqual(res["error_breakdown"], {
                "expected_refusal": 1,
                "http_503_backpressure": 1,
                "unexpected_5xx": 1,
            })
            self.assertEqual(sum(res["error_breakdown"].values()), res["counters"]["errors"])
            self.assertEqual(classify_http_outcome(exc=TimeoutError("timed out")), "timeout")
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2.0)

        # Confirm C++20 CloudCoalesceGate fix & unit test are wired in edge_perception_cpp
        hpp = (ROOT / "src/edge_perception_cpp/src/perception_core.hpp").read_text(encoding="utf-8")
        node_cpp = (ROOT / "src/edge_perception_cpp/src/edge_perception_node.cpp").read_text(encoding="utf-8")
        test_cpp = (ROOT / "src/edge_perception_cpp/test/perception_core_test.cpp").read_text(encoding="utf-8")
        self.assertIn("struct CloudCoalesceGate", hpp)
        self.assertIn("st.coalesce_gate.should_flush", node_cpp)
        self.assertIn("test_p14_cloud_coalesce_gate_prevents_period_doubling_and_deadtime", test_cpp)


if __name__ == "__main__":
    unittest.main()
