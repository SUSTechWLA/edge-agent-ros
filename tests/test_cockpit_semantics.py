"""The live monitor only projects bounded, source-backed observations into a fresh pose frame."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import importlib.util
import json
import os
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console" / "server"))
from cockpit_semantics import SemanticObservations


class SemanticMonitorTests(unittest.TestCase):
    def setUp(self):
        self.hub = SemanticObservations("/edge/semantic/observation")
        self.obs = dict(frame="odom", source_id="observer:sign-7", source_kind="fixture",
                        label="门牌", stamp_s=110.0, point=[.7, .1], pose=[0, 0, 0],
                        confidence=.8, evidence_ref="a" * 64)
        self.sources = {"pose": {"fresh": True, "data": {"frame": "odom", "x": 0, "y": 0}, "stamp_s": 111.0}}

    def receive(self, row, arrival=7.0, source_now=111.0):
        with patch("cockpit_semantics.time.monotonic", return_value=arrival):
            self.hub.receive(SimpleNamespace(data=json.dumps(row)), source_now)

    def test_receipt_keeps_complete_claims_and_leaves_unlinked_observations_visible(self):
        self.receive(dict(self.obs, entity_id="door-left", map_id="site", map_revision="r1"))
        self.receive(dict(self.obs, entity_id="door-right", evidence_ref="1"*64))
        rows = self.hub.registered(self.sources, 7.1, 111.0)
        linked, unlinked = sorted(rows, key=lambda row: "entity_id" not in row)
        self.assertEqual((linked["entity_id"], linked["map_id"], linked["map_revision"]), ("door-left", "site", "r1"))
        self.assertNotIn("entity_id", unlinked)

    def test_valid_source_keeps_position_and_clock_and_expires_even_when_ros_clock_pauses(self):
        self.receive(self.obs)
        self.receive(self.obs, arrival=9.5)
        projected = self.hub.registered(self.sources, 9.5, 111.0)
        self.assertEqual(len(projected), 1)
        self.assertEqual(projected[0]["point"], [.7, .1])
        self.assertEqual(projected[0]["source_id"], "observer:sign-7")
        self.assertEqual(projected[0]["stamp_s"], 110.0)
        self.assertEqual(projected[0]["topic"], "/edge/semantic/observation")
        self.assertEqual(self.hub.registered(self.sources, 11, 111.0), [])
        for invalid_clock in (None, float("nan"), 0, 109.9, 113.01):
            self.assertEqual(self.hub.registered(self.sources, 9, invalid_clock), [])

    def test_refuses_stale_future_invalid_or_other_frame_without_suppressing_a_valid_source(self):
        invalid = [
            {"stamp_s": 112.0}, {"stamp_s": 106.0}, {"stamp_s": "110"}, {"frame": "camera"},
            {"source_id": ""}, {"source_kind": ""}, {"evidence_ref": "unverified"},
            {"point": [.8, None]}, {"point": [20.0, 20.0]}, {"confidence": 1.1},
        ]
        for i, edits in enumerate(invalid):
            self.receive(dict(self.obs, **({"evidence_ref": format(i,"064x")} | edits)))
        self.assertEqual(self.hub.registered(self.sources, 7, 111.0), [])
        self.receive(self.obs)
        self.sources["pose"]["fresh"] = False
        self.assertEqual(self.hub.registered(self.sources, 7, 111.0), [])
        self.sources["odom"] = dict(self.sources["pose"], fresh=True)
        self.assertEqual([item["source_id"] for item in self.hub.registered(self.sources, 7, 111.0)], ["observer:sign-7"])

    def test_bounds_distinct_records_and_ignores_oversized_strings(self):
        for i in range(36):
            self.receive(dict(self.obs, evidence_ref=format(i,"064x")))
        self.hub.receive(SimpleNamespace(data="x"*8200), 111.0)
        self.hub.receive(SimpleNamespace(data="{}"), 111.0)
        self.assertEqual(len(self.hub.registered(self.sources, 7, 111.0)), 32)

    def test_epoch_reset_discards_semantics_and_registered_cloud_at_repeated_clock_stamp(self):
        from cockpit_streams import CockpitStreamHub
        hub = CockpitStreamHub(None)
        hub._node = SimpleNamespace(environment="simulation", sim_clock=111.0)
        self.hub = hub._semantics
        self.receive(self.obs, arrival=7)
        hub._registered_clouds["rgbd_cloud"] = (7, {"stamp_ns": "111000000000"})
        with patch("cockpit_streams.time.monotonic", return_value=7.5):
            previous = hub.summary({"sources": self.sources})
            self.assertEqual(len(previous["semantic_observations"]), 1)
            self.assertIsNotNone(previous["rgbd_cloud"])
            hub._node.sim_clock = 109
            hub.reset_time()
            self.receive(self.obs, arrival=7.5, source_now=109)
            hub._node.sim_clock = 111
            current = hub.summary({"sources": self.sources})
            self.assertEqual(current["semantic_observations"], [])
            self.assertIsNone(current["rgbd_cloud"])


@unittest.skipUnless(importlib.util.find_spec("rclpy"), "requires ROS 2")
class SemanticRosRegistrationTests(unittest.TestCase):
    def test_ros_subscription_reports_remapped_topic_and_obeys_sim_clock(self):
        import rclpy
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.node import Node
        from rclpy.qos import qos_profile_sensor_data
        from std_msgs.msg import String
        from cockpit_streams import CockpitStreamHub

        root = Path(__file__).resolve().parents[1]
        manifest = root / "artifacts/verification/sdd067-autocal-explore-nav-20261128/published-blank-map/manifest.json"
        item = json.loads(manifest.read_text(encoding="utf-8"))["metadata"]["semantic"][0]["observations"][0]
        topic = "/console_test_semantics/evidence"
        context = Context()
        rclpy.init(context=context, args=[])
        self.addCleanup(context.shutdown)
        node = Node("console_test_semantics", context=context,
                    cli_args=["--ros-args", "-r", "/console_test_semantics/in:=" + topic])
        self.addCleanup(node.destroy_node)
        executor = SingleThreadedExecutor(context=context)
        self.addCleanup(executor.shutdown)
        executor.add_node(node)
        node.environment = "simulation"
        node.sim_clock = item["stamp_s"] + .15
        with patch.dict(os.environ, EDGE_SURVEY_SEMANTIC_TOPIC="/console_test_semantics/in"):
            hub = CockpitStreamHub(node)
        publisher = node.create_publisher(String, topic, qos_profile_sensor_data)
        snapshot = {"sources": {"pose": {"fresh": True, "stamp_s": node.sim_clock,
                    "data": {"frame": item["frame"], "x": 0.0, "y": 0.0}}}}
        deadline = time.monotonic() + 5
        observations = []
        while time.monotonic() < deadline and not observations:
            publisher.publish(String(data=json.dumps(item)))
            executor.spin_once(timeout_sec=.05)
            observations = hub.summary(snapshot)["semantic_observations"]
        self.assertEqual([row["evidence_ref"] for row in observations], [item["evidence_ref"]])
        self.assertEqual(observations[0]["topic"], topic)
        node.sim_clock = item["stamp_s"] - 1
        self.assertEqual(hub.summary(snapshot)["semantic_observations"], [])
        node.sim_clock = item["stamp_s"] + 4
        self.assertEqual(hub.summary(snapshot)["semantic_observations"], [])


if __name__ == "__main__":
    unittest.main()
