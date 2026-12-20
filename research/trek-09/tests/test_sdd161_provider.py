"""SDD-161. Directory-pinned decisions, dialogue and transport on a private loopback site."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from edge_contracts.service_directory import ServiceSnapshot
from navigation.open_floor import PLUGIN, SERVICE
from navigation.open_floor.journal import Journal
from navigation.open_floor.provider import Provider


ORDER = "请检查本层所有会议室，只在门外观察，有人或看不清就标为待复核，低电先回桩充电继续查，最后回到起点汇报检查结果。"
DEPENDENCY = dict(schema_version=1, id="local-frontier", version="1.2.0",
                  provides=["exploration.frontier"], requires=[], endpoint="http://127.0.0.1:1/frontier")


def frame():
    return dict(map_id="test", width=7, height=7, frame=0, pose=[2, 3], dock=[2, 2],
                energy=20, reserve=5, capacity=30, cells=[[x, y, 0] for x in range(7) for y in range(7)],
                doors=[dict(entity_id="r1", label="听雨", category="会议室", zone="西区", point=[3, 3])])


def receipt(command):
    return dict(command=command, frame=1, pose=[3, 3], energy=19, event_id="site.1", stopped=True)


class Site(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.publish(DEPENDENCY)

    def publish(self, descriptor):
        path = self.directory / (descriptor["id"] + ".json")
        path.write_text(json.dumps(descriptor), encoding="utf-8")

    def binding(self):
        return ServiceSnapshot(self.directory).pin(SERVICE)["binding"]

    def request(self, kind, rid, **extra):
        request = dict(kind=kind, request_id=rid, task_id="order", trace_id="trace", binding=self.original)
        request.update(extra)
        return request


class Decisions(Site):
    def setUp(self):
        super().setUp()
        self.log = Journal(self.directory / "tasks.db")
        self.addCleanup(self.log.close)
        self.provider = Provider(self.directory, self.log)
        self.manifest = self.provider.descriptor(8123)
        self.publish(self.manifest)
        self.original = self.binding()
        self.start = self.request("start", "create", text=ORDER)
        self.step = self.request("step", "step", observation=frame())
        self.read = self.request("read", "read")
        self.send = self.provider.reply

    def test_manifest_and_dependency_identity_are_bound_to_the_original_task(self):
        self.send(self.start)
        for change in ({"version": "new"}, {"endpoint": "http://127.0.0.1:8124/floor"},
                       {"provides": [SERVICE, "other"]}, {"requires": []}):
            with self.subTest(change=change):
                self.publish(dict(self.manifest, **change))
                with self.assertRaises(ValueError):
                    self.send(dict(self.start, task_id="other", binding=self.binding()))
        self.publish(self.manifest)
        self.publish(dict(DEPENDENCY, version="new"))
        with self.assertRaises(ValueError):
            self.send(self.step)
        with self.assertRaises(ValueError):
            self.send(dict(self.step, binding=self.binding()))
        self.send(dict(self.start, task_id="other", binding=self.binding()))
        self.publish(DEPENDENCY)
        self.assertEqual(self.send(self.read)["summary"]["frame"], 0)
        self.assertEqual(len(self.log.events("order")), 1)

    def test_conflict_missing_manifest_and_wrong_owner(self):
        self.send(self.start)
        self.publish(dict(self.manifest, id="other-plugin"))
        with self.assertRaises(ValueError):
            self.send(self.read)
        (self.directory / "other-plugin.json").unlink()
        for manifest in (self.manifest, DEPENDENCY):
            with self.subTest(removed=manifest["id"]):
                (self.directory / (manifest["id"] + ".json")).unlink()
                with self.assertRaises(ValueError):
                    self.send(self.read)
                self.publish(manifest)
        for request in (dict(self.start, request_id="new"), dict(self.read, trace_id="different"),
                        dict(self.step, trace_id="another"), dict(self.read, task_id="unknown"),
                        dict(self.read, binding="obsolete"), dict(self.step, state={})):
            with self.assertRaises(ValueError):
                self.send(request)
        self.assertEqual(len(self.log.events("order")), 1)

    def test_revise_future_work_while_one_command_is_in_flight(self):
        self.send(self.start)
        self.send(dict(self.start, task_id="second", trace_id="b"))
        command = self.send(self.step)["command"]
        self.assertEqual((command["revision"], command["point"]), (0, [3, 3]))
        status = self.request("dialogue", "status", text="现在进度怎么样？", revision=0)
        self.assertEqual(self.send(status)["decision"], "status")
        edit = self.request("dialogue", "skip", text="跳过东区", revision=0)
        self.assertEqual(self.send(edit)["decision"], "revised")
        priority = self.request("dialogue", "priority", text="先检查西区", revision=1)
        self.assertEqual(self.send(priority)["decision"], "revised")
        self.assertEqual(self.send(dict(edit, request_id="stale", text="恢复东区"))["decision"], "stale_revision")
        replay = self.send(edit)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["decision"], "revised")
        self.assertEqual(replay["summary"]["revision"], 2)
        self.assertEqual(replay["summary"]["operation_id"], command["operation_id"])
        self.assertIsNone(self.send(self.step)["command"])
        with self.assertRaises(ValueError):
            self.send(dict(edit, text="跳过西区"))
        with self.assertRaises(ValueError):
            self.send(dict(self.step, request_id="premature"))
        ack = self.request("ack", "ack", receipt=receipt(command))
        with self.assertRaises(ValueError):
            self.send(dict(ack, receipt=receipt(dict(command, revision=2))))
        self.assertEqual(self.send(ack)["summary"]["frame"], 1)
        self.assertTrue(self.send(ack)["replayed"])
        self.assertIsNone(self.send(self.step)["command"])
        self.assertEqual(self.send(self.read)["summary"]["excluded"], ["东区"])
        self.assertEqual(self.send(dict(self.read, task_id="second", trace_id="b"))["summary"]["revision"], 0)
        self.assertEqual([e["request_id"] for e in self.log.events("order")],
                         ["create", "step", "status", "skip", "priority", "stale", "ack"])

    def test_draining_allows_original_ack_and_read_only(self):
        self.send(self.start)
        cmd = self.send(self.step)["command"]
        for item in (self.manifest, DEPENDENCY):
            with self.subTest(drain=item["id"]):
                self.publish(dict(item, draining=True))
                self.assertEqual(self.send(self.read)["summary"]["operation_id"], cmd["operation_id"])
                for request in (self.step, dict(self.start, task_id="blocked"),
                                self.request("dialogue", "edit", text="跳过东区", revision=0)):
                    with self.assertRaises(ValueError):
                        self.send(request)
                self.publish(item)
        self.publish(dict(self.manifest, draining=True))
        self.assertIsNone(self.send(self.request("ack", "settle", receipt=receipt(cmd)))["summary"]["operation_id"])
        self.publish(self.manifest)
        self.assertEqual(self.send(self.read)["summary"]["frame"], 1)

    def test_read_only_frontier_runs_once_outside_the_transaction(self):
        self.send(self.start)
        step = dict(self.step, observation=dict(frame(), doors=[]))
        def compute(data):
            self.assertFalse(self.log._db.in_transaction)
            self.assertNotIn("doors", data)
            return dict(state="WAYPOINT", goal=[1.4, 1.4])
        with patch("navigation.open_floor.provider.frontier_client", return_value=compute) as factory:
            self.assertEqual(self.send(step)["command"]["point"], [3, 3])
            self.assertIsNone(self.send(step)["command"])
            factory.assert_called_once_with(DEPENDENCY["endpoint"])
        self.assertEqual(len(self.log.events("order")), 2)

    def test_non_frontier_target_and_incompatible_checkpoint_are_rejected(self):
        for endpoint in ("http://127.0.0.1:1/another", "http://127.0.0.1:8123/frontier"):
            self.publish(dict(DEPENDENCY, endpoint=endpoint))
            with self.assertRaises(ValueError):
                self.send(dict(self.start, binding=self.binding()))
        self.publish(DEPENDENCY)
        self.send(self.start)
        self.log.apply("order", "trace", "incompatible", {},
                       lambda state: (dict(state, version="later"), {}))
        for request in (self.read, self.step, self.start):
            with self.assertRaises(ValueError):
                self.send(request)
        self.assertEqual(len(self.log.events("order")), 2)

    def test_frontier_replaced_during_computation_never_dispatches(self):
        self.send(self.start)
        def swap(_):
            self.publish(dict(DEPENDENCY, version="new"))
            return dict(state="WAYPOINT", goal=[1.4, 1.4])
        with patch("navigation.open_floor.provider.frontier_client", return_value=swap):
            with self.assertRaises(ValueError):
                self.send(dict(self.step, observation=dict(frame(), doors=[])))
        self.assertIsNone(self.log.load("order")["pending"])
        self.assertEqual(len(self.log.events("order")), 1)


class Loopback(Site):
    @contextmanager
    def start_server(self, port=0):
        args = [sys.executable, "-B", "-E", "-s", "-m", "navigation.open_floor.provider",
                "--directory", str(self.directory), "--db", str(self.directory / "ledger.db"), "--port", str(port)]
        with subprocess.Popen(args, cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as server:
            try:
                line = server.stdout.readline()
                if not line:
                    self.fail(server.stderr.read().decode(errors="replace"))
                manifest = json.loads(line)
                endpoint = urlsplit(manifest["endpoint"])
                self.assertEqual(endpoint.hostname, "127.0.0.1")
                self.port = endpoint.port
                yield manifest
            finally:
                server.terminate()
                server.wait(timeout=5)

    def post(self, data, expected=200):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as connection:
            body = data if isinstance(data, bytes) else json.dumps(data).encode()
            connection.request("POST", "/floor", body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, expected, raw[:500])
            if expected == 200:
                return json.loads(raw)

    def test_same_port_cold_restart_returns_pending_id_not_command(self):
        with self.start_server() as first:
            self.assertFalse((self.directory / (PLUGIN + ".json")).exists())
            self.publish(first)
            self.original = self.binding()
            start = self.request("start", "initial", text=ORDER)
            self.post(dict(start, state={}), 400)
            self.post(dict(start, trace_id=None), 400)
            self.post(b'{"kind":"start","kind":"read"}', 400)
            self.post(start)
            step = self.request("step", "run", observation=frame())
            cmd = self.post(step)["command"]
        with self.start_server(self.port) as second:
            self.assertEqual(first, second)
            replay = self.post(step)
            self.assertTrue(replay["replayed"])
            self.assertIsNone(replay["command"])
            self.assertEqual(replay["summary"]["operation_id"], cmd["operation_id"])
            self.post(dict(step, task_id="wrong"), 400)
            done = self.post(self.request("ack", "settle", receipt=receipt(cmd)))
            self.assertEqual(done["summary"]["frame"], 1)


if __name__ == "__main__":
    unittest.main()
