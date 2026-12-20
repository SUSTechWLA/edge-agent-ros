"""SDD-138 AC-1..3/5/6. Real HTTP, workers and ledger with gated model, tool and witness."""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agent")]
import planning
import service
from edge_contracts.errors import OperationCanceled, OutcomeUnknown, Refused
from tests.test_sdd113_world import session


FIRST = "读取工位记录"
OLD, NEW = "现在的车速是多少呀？", "给我最近的激光回波读数"
MODEL = "qwen2.5:1.5b"
PROFILE = dict(version="test", protocol="ollama", model=MODEL, options={"temperature":0},
               url="http://127.0.0.1:11434")
CAPS = {key:dict(id=key, description=text, version="1.0.0", parameters={}, effect="read")
        for key, text in (("read_work", FIRST), ("read_scan", "读取最近回波"), ("read_speed", "读取车速"))}


class HostConfiguration(unittest.TestCase):
    def test_shared_startup_is_opt_in_and_rejects_invalid_mode_before_locking(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            home = Path(tmp)
            os.environ["EDGE_DUPLEX_MODE"] = "invalid"
            with self.assertRaises(ValueError):
                service.open_journal(home)
            self.assertFalse((home / "agent.lock").exists())
            for mode in (None, "off", "baseline", "serial", "ahead"):
                with self.subTest(mode=mode), ExitStack() as stack:
                    if mode is None:
                        os.environ.pop("EDGE_DUPLEX_MODE")
                    else:
                        os.environ["EDGE_DUPLEX_MODE"] = mode
                    journal = service.open_journal(home)
                    stack.callback(journal.owner.close)
                    stack.callback(journal.db.close)
                    if mode in (None, "off"):
                        self.assertIsNone(getattr(journal, "duplex", None))
                    else:
                        self.assertIs(journal.duplex.journal, journal)
                        self.assertEqual(journal.duplex.mode, mode)
                        self.assertTrue(journal.duplex.close())


class Interrupted(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"EDGE_PLUGIN_DIR":str(home), "EDGE_TRACE_CONTENT":"redacted"}))
        for name in ("EDGE_READ_AUTHORITY", "EDGE_FEEDBACK_POLICY", "EDGE_READ_OPERATOR_POLICY"):
            os.environ.pop(name, None)
        def world(profile, trace, task=None, **kwargs):
            task_id = trace.context["task_id"]
            return session(task_id=task_id, trace_id=task_id,
                           read_topics={"read_speed":["车速"],"read_scan":["最近的激光回波"]})
        stack.enter_context(patch.object(planning.world_context, "configured_world", world))
        stack.enter_context(patch.object(planning, "planner_profile", return_value=PROFILE))
        self.caps = {k:dict(v) for k,v in CAPS.items()}
        stack.enter_context(patch.object(service, "registry", return_value=self.caps))
        witness = dict(service="verify.ready", plugin_id="witness", plugin_version="1.0.0", binding="test")
        policy = dict(tools={"read_work":["verify.ready"]}, outcomes={})
        stack.enter_context(patch.object(service.runtime_plugins, "load_policy", return_value=policy))
        stack.enter_context(patch.object(service.runtime_plugins, "verify", self.verify))
        directory = stack.enter_context(patch.object(service.runtime_plugins, "snapshot"))
        directory.return_value.pin.return_value = witness
        self.calls, self.models, self.checks = [], [], []
        self.failure, self.verdict = None, "pass"
        self.model_gate, self.tool_gate, self.approval = Event(), Event(), Event()
        os.environ["EDGE_DUPLEX_MODE"] = "ahead"
        self.journal = service.open_journal(home)
        stack.callback(self.journal.owner.close)
        stack.callback(self.journal.db.close)
        self.journal.duplex.request = self.model
        stack.callback(self.journal.duplex.close)
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), service.Handler))
        server.journal = self.journal
        self.base = f"http://127.0.0.1:{server.server_port}/agent/"
        self.opener = build_opener(ProxyHandler({}))
        http = Thread(target=server.serve_forever, args=(.01,), daemon=True)
        http.start()
        stack.callback(http.join, 2)
        stack.callback(server.shutdown)
        stop = Event()
        for plan, verify in ((True, False), (False, False), (False, True)):
            worker = Thread(target=service.worker, args=(self.journal, SimpleNamespace(run=self.run_tool),
                            plan, verify, lambda: not stop.is_set()), daemon=True)
            worker.start()
            stack.callback(worker.join, 2)
        stack.callback(stop.set)
        for gate in (self.model_gate, self.tool_gate, self.approval):
            stack.callback(gate.set)

    def model(self, url, body, timeout):
        text = json.loads(body["messages"][-1]["content"])["request"]
        self.models.append(text)
        if not self.model_gate.wait(8):
            raise TimeoutError()
        return dict(model=MODEL, done=True, done_reason="stop",
                    message={"content":json.dumps({"tools":[{OLD:1, NEW:0}[text]]})})

    def run_tool(self, step, op, cap, trace, context):
        self.calls.append((op, step["tool"]))
        if step["tool"] == "read_work":
            if not self.tool_gate.wait(8):
                raise TimeoutError()
            if self.failure:
                raise self.failure("test")
        return {"observed":step["tool"], "operation":op}

    def verify(self, pin, request, trace):
        self.checks.append(request["operation_id"])
        if not self.approval.wait(8):
            raise TimeoutError()
        return {"verdict":self.verdict, "evidence":{"operation":request["operation_id"]}}

    def api(self, path, status=202, **body):
        req = Request(self.base+path, data=json.dumps(body).encode() if body else None,
                      headers={"Content-Type":"application/json"})
        try:
            response = self.opener.open(req, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            result = json.load(response)
            self.assertEqual(response.code, status, result)
            return result

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            if time.monotonic() > deadline:
                record = self.journal.get("trip")
                self.fail(str((record["state"], record["detail"], self.calls, self.models, self.checks)))
            time.sleep(.005)

    def submit(self, task="trip"):
        self.api("sequence", id=task, stages=[FIRST, OLD])
        self.wait(lambda: (task+"/step/1", "read_work") in self.calls and self.models)

    def terminal(self, state, task="trip"):
        self.wait(lambda: self.journal.get(task)["state"] == state)
        return self.api("tasks?id="+task, status=200)

    def settle(self):
        self.model_gate.set()
        self.tool_gate.set()
        self.approval.set()
        self.wait(lambda: self.journal.get("trip")["state"] in ("BLOCKED","SUCCEEDED","RECOVERY_REQUIRED"))
        return self.api("tasks?id=trip", status=200)

    def test_baseline_cannot_dispatch_after_world_is_revoked(self):
        self.journal.duplex.mode = "baseline"
        original = planning.world_context.configured_world
        def revoked(profile, trace, *args, **kwargs):
            if trace.context.get("operation_id") == "trip/step/2":
                raise Refused("world provider removed")
            return original(profile, trace, *args, **kwargs)

        def baseline(url, body, timeout):
            context = json.loads(body["messages"][-1]["content"])
            self.models.append(context["request"])
            reply = dict(snapshot_id=context["world"]["snapshot_id"], disposition="execute",
                         steps=[dict(tool="read_speed", args={})], reason="已核实目标")
            return dict(model=MODEL, done=True, done_reason="stop", message={"content":json.dumps(reply)})

        prompt = dict(id="planner.system", text="test", version="1", sha256="0"*64)
        with patch.object(planning, "contract", return_value=prompt), \
                patch.object(planning, "local_http_json", baseline), \
                patch.object(planning.world_context, "configured_world", revoked):
            self.api("sequence", id="trip", stages=[FIRST, OLD])
            result = self.settle()
        self.assertEqual(self.models, [OLD])
        self.assertEqual([e["kind"] for e in result["events"]].count("planned"), 2)
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(self.calls, [("trip/step/1", "read_work")])

    def test_tool_starts_draining_during_dispatch_observation(self):
        original = planning.world_context.configured_world
        def draining(profile, trace, *args, **kwargs):
            if trace.context.get("operation_id") == "trip/step/2":
                self.caps["read_speed"] = dict(self.caps["read_speed"], status="draining")
            return original(profile, trace, *args, **kwargs)

        with patch.object(planning.world_context, "configured_world", draining):
            self.submit()
            result = self.settle()
        self.assertEqual(self.caps["read_speed"]["status"], "draining")
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(self.calls, [("trip/step/1", "read_work")])

    def test_deterministic_stages_do_not_depend_on_model_startup(self):
        with patch.object(planning, "planner_profile", side_effect=Refused("invalid model profile")):
            self.api("sequence", id="trip", stages=[FIRST, CAPS["read_speed"]["description"]])
            result = self.settle()
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertEqual(result["llm_calls"], 0)
        self.assertEqual(self.calls, [("trip/step/1", "read_work"), ("trip/step/2", "read_speed")])

    def test_pause_and_change_suffix_during_blocked_model(self):
        self.submit()
        self.api("pause", id="trip")
        edit = dict(id="trip", revision=0, from_stage=1, stages=[NEW])
        for _ in range(2):
            self.assertEqual(self.api("revise", **edit)["sequence"]["revision"], 1)
        self.api("revise", status=409, **{**edit, "stages":[OLD]})
        self.api("tasks", status=409, id="trip", text=FIRST)
        self.api("sequence", id="trip", stages=[FIRST, OLD])
        self.tool_gate.set()
        self.wait(lambda: self.journal.get("trip")["steps"][0]["status"] == "VERIFYING")
        self.assertEqual(self.journal.get("trip")["state"], "PAUSED")
        self.assertFalse(self.checks)
        self.api("resume", id="trip")
        self.wait(lambda: self.checks)
        self.model_gate.set()
        self.wait(lambda: NEW in self.models)
        self.assertEqual(self.calls, [("trip/step/1", "read_work")])
        self.approval.set()
        result = self.terminal("SUCCEEDED")
        self.assertEqual(self.calls, [("trip/step/1", "read_work"), ("trip/step/2", "read_scan")])
        self.assertEqual(self.models, [OLD, NEW])
        self.assertEqual(self.checks, ["trip/step/1"])
        events = [e["kind"] for e in result["events"]]
        self.assertEqual(events.count("sequence_revised"), 1)
        self.assertLess(events.index("verification_passed"), events.index("duplex.consumed"))
        self.assertLess(events.index("duplex.consumed"), len(events)-1-events[::-1].index("dispatch"))

    def test_unrelated_task_completes_while_model_still_waits(self):
        self.submit()
        self.tool_gate.set()
        self.approval.set()
        self.wait(lambda: self.journal.get("trip")["sequence"]["active"] == 1)
        self.api("tasks", id="other", text=CAPS["read_scan"]["description"])
        self.assertEqual(self.terminal("SUCCEEDED", "other")["llm_calls"], 0)
        self.assertEqual(self.journal.get("trip")["state"], "PLANNING")
        self.model_gate.set()
        self.terminal("SUCCEEDED")
        self.assertEqual(self.models, [OLD])
        self.assertEqual(self.calls, [("trip/step/1","read_work"), ("other/step/1","read_scan"),
                                      ("trip/step/2","read_speed")])

    def test_revise_twice_while_first_candidate_is_inflight_only_computes_latest(self):
        self.submit()
        first_edit = dict(id="trip", revision=0, from_stage=1, stages=[CAPS["read_speed"]["description"]])
        self.api("revise", **first_edit)
        self.api("revise", id="trip", revision=1, from_stage=1, stages=[NEW])
        self.assertEqual(self.api("revise", **first_edit)["sequence"]["revision"], 2)
        self.model_gate.set()
        self.wait(lambda: len(self.models) == 2)
        self.tool_gate.set()
        self.approval.set()
        result = self.terminal("SUCCEEDED")
        self.assertEqual(self.models, [OLD, NEW])
        self.assertEqual(self.calls, [("trip/step/1","read_work"), ("trip/step/2","read_scan")])
        self.assertEqual([e["kind"] for e in result["events"]].count("sequence_revised"), 2)

    def test_changed_binding_after_model_reply_cannot_reuse_old_candidate(self):
        self.submit()
        self.model_gate.set()
        self.wait(lambda: any(e["kind"] == "duplex.ready" for e in self.journal.event_page("trip")[0]))
        self.caps["read_speed"]["version"] = "2.0.0"
        self.tool_gate.set()
        self.approval.set()
        result = self.terminal("BLOCKED")
        self.assertEqual(self.calls, [("trip/step/1","read_work")])
        self.assertEqual(self.models, [OLD])
        self.assertIn("duplex.discarded", [e["kind"] for e in result["events"]])

    def test_canceled_predecessor_cannot_leak_slot_or_dispatch(self):
        self.failure = OperationCanceled
        self.submit()
        self.tool_gate.set()
        self.terminal("CANCELED")
        self.failure = None
        self.model_gate.set()
        self.submit("replacement")
        self.wait(lambda: len(self.models) == 2)
        self.approval.set()
        result = self.terminal("SUCCEEDED", "replacement")
        self.assertIn("duplex.consumed", [e["kind"] for e in result["events"]])
        self.assertEqual(self.calls, [("trip/step/1","read_work"), ("replacement/step/1","read_work"),
                                      ("replacement/step/2","read_speed")])

    def test_failed_witness_blocks_candidate(self):
        self.verdict = "fail"
        self.submit()
        self.model_gate.set()
        self.wait(lambda: any(e["kind"] == "duplex.ready" for e in self.journal.event_page("trip")[0]))
        self.tool_gate.set()
        self.approval.set()
        result = self.terminal("BLOCKED")
        self.assertEqual(result["sequence"]["active"], 0)
        self.assertEqual(self.calls, [("trip/step/1", "read_work")])
        self.assertNotIn("duplex.consumed", [e["kind"] for e in result["events"]])

    def test_unknown_predecessor_keeps_original_operation(self):
        self.failure = OutcomeUnknown
        self.submit()
        self.tool_gate.set()
        result = self.terminal("RECOVERY_REQUIRED")
        self.assertEqual(result["steps"][0]["operation_id"], "trip/step/1")
        self.api("retry", status=409, id="trip")
        self.model_gate.set()
        self.assertEqual(self.calls, [("trip/step/1", "read_work")])


if __name__ == "__main__":
    unittest.main()
