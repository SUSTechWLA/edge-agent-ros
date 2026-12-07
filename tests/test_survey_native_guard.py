import unittest
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ros_adapter.guarded_survey import SurveyGuard, only_endpoint


class NativeSurveyGuardTest(unittest.TestCase):
    def setUp(self):
        self.guard = SurveyGuard()
        self.guard.task = "field-a"
        self.boot = "a" * 32
        self.guard.state(f"v1 {self.boot} 4 held gw-test", 10.)
        self.guard.operation("field-a.step.2/leg/3/waypoint/1", 10.)

    def drive(self, seq=1, v=-.14, w=.25):
        return f"v1 {self.boot} 4 gw-test drive {seq} {v} {w}"

    def test_lease_sequence_task_and_independent_freshness(self):
        g = self.guard
        g.receive(self.drive(), 10.)
        self.assertEqual(g.velocity(10.1), (-.14, .25))
        self.assertEqual(g.velocity(10.26), (0., 0.))
        g.receive(self.drive(), 10.11)
        self.assertEqual(g.velocity(10.12), (0., 0.))
        g.receive(self.drive(2), 10.12)
        g.operation("field-ab/leg/3/waypoint/1", 10.13)
        g.receive(self.drive(3), 10.14)
        self.assertEqual(g.velocity(10.15), (0., 0.))
        g.operation("field-a/leg/4/waypoint/1", 10.15)
        for i, (v, w) in enumerate([(-.141, 0.), (.181, 0.), (0., -.251)], 4):
            g.receive(self.drive(i, v, w), 10.16)
            self.assertEqual(g.velocity(10.17), (0., 0.))
        g.receive(self.drive(7), 10.19)
        g.state(f"v1 {self.boot} 5 ready -", 10.2)
        g.receive(self.drive(8), 10.21)
        self.assertEqual(g.velocity(10.22), (0., 0.))
        self.assertFalse(g.idle(10.22))
        g.operation("", 10.23)
        self.assertFalse(g.idle(10.23))
        g.operation("idle", 10.23)
        self.assertTrue(g.idle(10.23))
        self.assertFalse(g.idle(11.))

    def test_parallel_writer_wrong_type_and_unknown_owner_are_denied(self):
        chan = "/edge/body/command"
        writer = SimpleNamespace(node_namespace="/", node_name="edge_gateway", topic_type="std_msgs/msg/String")
        graph = {chan: [writer]}
        node = SimpleNamespace(get_publishers_info_by_topic=graph.__getitem__)
        self.assertTrue(only_endpoint(node, chan, "edge_gateway"))
        graph[chan].append(writer)
        self.assertFalse(only_endpoint(node, chan, "edge_gateway"))
        graph[chan].pop()
        writer.node_name = "_NODE_NAME_UNKNOWN_"
        self.assertFalse(only_endpoint(node, chan, "edge_gateway"))
        writer.node_name, writer.topic_type = "edge_gateway", "geometry_msgs/msg/Twist"
        self.assertFalse(only_endpoint(node, chan, "edge_gateway"))


if __name__ == "__main__":
    unittest.main()
