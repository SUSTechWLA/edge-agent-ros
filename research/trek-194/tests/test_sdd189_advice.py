"""SDD-189. Isolated real Adapter, real service dependency and synthetic Ollama responses."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from functools import partial
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import mission_advice
from agent.mission_advice import Advice
from tests.system.sdd189_adapter import local_adapter


MODEL = "qwen3:1.7b"
ROLE = "mission.resolve"
PROMPT = "根据两份见证选择房间。"
FACTS = {"question": "刚才说的那间还有人吗？", "rooms": ["A", "B"]}
SCHEMA = {"type": "object", "properties": {"room": {"type": "string", "enum": ["A", "B"]}},
          "required": ["room"], "additionalProperties": False}
ROLES = {ROLE: (PROMPT, SCHEMA)}
GOOD = {"model": MODEL, "message": {"role": "assistant", "content": '{"room":"B"}',
                                     "thinking": "discard_private_thought"},
        "done": True, "done_reason": "stop", "eval_count": 3, "prompt_eval_count": 42}


class Ollama(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, json.loads(body), dict(self.headers)))
        self.server.on_receive()
        answer = json.dumps(self.server.answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


class MissionAdvice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), Ollama))
        worker = threading.Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(cls.server.shutdown)
        cls.upstream = f"http://127.0.0.1:{cls.server.server_port}"
        cls.before = os.environ.get("EDGE_MODEL_LOCAL_URL")
        cls.url = cls.enterClassContext(local_adapter(cls.root, cls.upstream, MODEL))

    def setUp(self):
        self.server.calls = []
        self.server.answer = deepcopy(GOOD)
        self.server.on_receive = lambda: None
        self.profile = dict(url=self.url, model=MODEL, timeout_s=6, think=False,
                            options=dict(temperature=0, num_ctx=16384, num_predict=512))
        self.context = dict(task_id="task.189", trace_id="trace.189", parent_event_id="parent.189",
                            call_id=self._testMethodName, request_id="request.189",
                            operation_id="operation.189", attempt_id="attempt.189")
        self.revision = 4

    def authorize(self, request):
        return (request["role"] == ROLE and request["revision"] == self.revision
                and request["context"]["task_id"] == self.context["task_id"]
                and request["facts"] == FACTS)

    def source(self, context):
        with closing(sqlite3.connect(self.root / "module-events.sqlite")) as journal:
            return [json.loads(row[0]) for row in journal.execute(
                "SELECT event FROM module_bus_events WHERE json_extract(event,'$.call_id')=? ORDER BY seq",
                (context["call_id"],))]

    def test_service_receipt_matches_source_and_upstream(self):
        with Advice(self.profile, ROLES, self.authorize) as advisor:
            result = advisor.ask(ROLE, self.context, FACTS, 4)
            self.assertEqual(result, {"room": "B"})
            result["room"] = "A"
            row, = advisor.records
            self.assertEqual((row["status"], row["proposal"]), ("accepted", {"room": "B"}))
            self.assertEqual(row["usage"], {"prompt_eval_count": 42, "eval_count": 3})
            self.assertEqual(row["context"], self.context)
            self.assertEqual(row["output_sha256"], hashlib.sha256(b'{"room":"B"}').hexdigest())
            self.assertGreater(row["elapsed_ms"], 0)
            (path, body, headers), = self.server.calls
            self.assertEqual((path, body["model"], body["format"]), ("/api/chat", MODEL, SCHEMA))
            self.assertEqual(body["options"], self.profile["options"])
            self.assertFalse(body["think"] or body["stream"])
            self.assertEqual(body["messages"][0], dict(role="system", content=PROMPT))
            self.assertEqual(json.loads(body["messages"][1]["content"]), FACTS)
            self.assertNotIn("Authorization", headers)
            self.assertFalse(any(key.startswith("X-Edge-") for key in headers))
            requested, completed = self.source(self.context)
            self.assertEqual(requested["parent_event_id"], self.context["parent_event_id"])
            self.assertEqual(completed["parent_event_id"], requested["event_id"])
            self.assertEqual(completed["event_id"], row["adapter"]["event_id"])
            self.assertEqual(completed["data"]["provider"], "ollama")
            self.assertEqual(completed["data"]["correlation"], self.context)
            self.assertEqual(completed["data"]["request_sha256"], row["input_sha256"])
            self.assertEqual(completed["data"]["route_sha256"], row["adapter"]["route_sha256"])
            self.assertEqual(completed["data"]["reported_model"], MODEL)
            trace = json.dumps([advisor.records, advisor.events, requested, completed], ensure_ascii=False)
            for marker in (FACTS["question"], PROMPT, "discard_private_thought"):
                self.assertNotIn(marker, trace)
        self.assertEqual(os.environ.get("EDGE_MODEL_LOCAL_URL"), self.before)
        self.assertEqual([e["plugin_id"] for e in advisor.events if e.get("to") == "DISPOSED"],
                         ["edge.mission.advice", "edge.model.advice"])
        with self.assertRaisesRegex(ValueError, "model.closed"):
            advisor.ask(ROLE, self.context, FACTS, 4)
        self.assertEqual(len(self.server.calls), 1)

    def test_pinned_local_llamacpp_route_and_legacy_replay(self):
        routes = {"schema_version": 1, "routes": {MODEL: {"provider": "llamacpp", "model": MODEL}}}
        self.server.answer = {"model": MODEL, "choices": [{"finish_reason": "stop",
                              "message": {"role": "assistant", "content": '{"room":"B"}'}}],
                              "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        with tempfile.TemporaryDirectory() as directory, local_adapter(directory, self.upstream, MODEL) as url:
            config = Path(directory) / "routes.json"
            original = config.read_bytes()
            config.write_text(json.dumps(routes), encoding="utf-8")
            options = dict(temperature=0, num_ctx=8192, num_predict=64, num_thread=2)
            profile = dict(self.profile, url=url, options=options)
            with Advice(profile, ROLES, self.authorize, routes=routes) as advisor:
                self.assertEqual(advisor.ask(ROLE, self.context, FACTS, 4), {"room":"B"})
                record, = advisor.records
                self.assertEqual(record["adapter"]["provider"], "llamacpp")
                self.assertEqual(record["adapter"]["reported_model"], MODEL)
                self.assertEqual(record["usage"], {"prompt_eval_count":10, "eval_count":5})
                path, body, headers = self.server.calls[0]
                self.assertEqual(path, "/v1/chat/completions")
                self.assertEqual(body["response_format"]["json_schema"]["schema"], SCHEMA)
                self.assertNotIn("Authorization", headers)
                self.assertNotIn("expected_route_sha256", body)
                self.assertNotIn("call_id", body)
                exchange = mission_advice._exchange
                def forged(*args):
                    status, reply = exchange(*args)
                    if args[2] == "/api/chat":
                        reply["adapter"].pop("provider")
                    return status, reply
                with patch.object(mission_advice, "_exchange", forged), self.assertRaisesRegex(
                        ValueError, "model.invalid_receipt"):
                    advisor.ask(ROLE, dict(self.context, call_id="missing-provider"), FACTS, 4)
                config.write_bytes(original)
                with self.assertRaisesRegex(ValueError, "model.route_changed"):
                    advisor.ask(ROLE, dict(self.context, call_id="swapped"), FACTS, 4)
            self.assertEqual(len(self.server.calls), 2)

    def test_older_ollama_receipt_remains_compatible(self):
        exchange = mission_advice._exchange
        def older(*args):
            status, reply = exchange(*args)
            if args[2] == "/api/chat":
                reply["adapter"].pop("provider")
                reply["adapter"]["adapter_version"] = "1.2.0"
            return status, reply
        with Advice(self.profile, ROLES, self.authorize) as advisor, patch.object(
                mission_advice, "_exchange", older):
            self.assertEqual(advisor.ask(ROLE, self.context, FACTS, 4), {"room": "B"})
            self.assertEqual(advisor.records[0]["adapter"]["provider"], "ollama")

    def test_wrong_authority_private_facts_bad_context_never_sent(self):
        with Advice(self.profile, ROLES, self.authorize) as advisor:
            for i, (role, facts, revision, change) in enumerate((
                ("other", FACTS, 4, {}), (ROLE, FACTS, 3, {}), (ROLE, {}, 4, {}),
                (ROLE, FACTS, 4, {"task_id": "other"}), (ROLE, FACTS, 4, {"trace_id": ""}),
                (ROLE, {"secret": "never_write_this"}, 4, {}), (ROLE, FACTS, 4, {"request_id": "不合法"}),
                (ROLE, {"question": "x" * 32768}, 4, {}))):
                context = dict(self.context, call_id=f"denied{i}", **change)
                with self.subTest(i=i), self.assertRaises(ValueError):
                    advisor.ask(role, context, facts, revision)
            self.assertEqual(len(advisor.records), 8)
            self.assertNotIn("never_write_this", str(advisor.records))
            self.assertTrue(all(r["status"] == "rejected" for r in advisor.records))
            self.assertEqual(self.server.calls, [])

    def test_inflight_revision_change_and_duplicate(self):
        self.server.on_receive = lambda: setattr(self, "revision", 5)
        with Advice(self.profile, ROLES, self.authorize) as advisor:
            with self.assertRaisesRegex(ValueError, "model.withdrawn"):
                advisor.ask(ROLE, self.context, FACTS, 4)
            self.assertIsNone(advisor.records[-1]["proposal"])
            with self.assertRaisesRegex(ValueError, "model.duplicate"):
                advisor.ask(ROLE, self.context, FACTS, 5)
            self.assertEqual(len(self.server.calls), 1)
            self.assertEqual(advisor.ask(ROLE, dict(self.context, call_id="new"), FACTS, 5), {"room": "B"})
            self.assertEqual(len(self.server.calls), 2)

    def test_concurrent_duplicate_one_upstream(self):
        with Advice(self.profile, ROLES, self.authorize) as advisor, ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(advisor.ask, ROLE, self.context, FACTS, 4) for _ in range(2)]
            self.assertCountEqual([str(f.exception()) for f in jobs], ["None", "model.duplicate"])
            self.assertEqual(len(self.server.calls), 1)
            self.assertEqual(len(self.source(self.context)), 2)

    def test_stop_admission_during_request_discards_proposal_and_releases(self):
        started = threading.Event()
        release = threading.Event()
        def hold():
            started.set()
            release.wait(6)
        self.server.on_receive = hold
        with ThreadPoolExecutor(2) as pool:
            advisor = Advice(self.profile, ROLES, self.authorize).__enter__()
            job = pool.submit(advisor.ask, ROLE, self.context, FACTS, 4)
            try:
                self.assertTrue(started.wait(4))
                closing = pool.submit(advisor.__exit__, None, None, None)
                for _ in range(100):
                    if not advisor._active:
                        break
                    time.sleep(.01)
                self.assertFalse(advisor._active)
                self.assertFalse(closing.done())
            finally:
                release.set()
            closing.result(timeout=5)
            with self.assertRaisesRegex(ValueError, "model.stale_or_unbound"):
                job.result()
            self.assertEqual(len(self.server.calls), 1)
            self.assertIsNone(advisor.records[-1]["proposal"])
            self.assertEqual(advisor.events[-1]["to"], "DISPOSED")

    def test_missing_adapter_or_invalid_schema_never_dispatches(self):
        for schema in (dict(SCHEMA, additionalProperties=True), {"type":"string"},
                       dict(SCHEMA, properties={"room":{"type":"array"}})):
            with self.assertRaises(ValueError):
                Advice(self.profile, {ROLE: (PROMPT, schema)}, self.authorize)
        with Advice(self.profile, ROLES, self.authorize) as advisor:
            with patch.object(mission_advice, "_exchange", side_effect=OSError("private_error")) as exchange:
                with self.assertRaisesRegex(ValueError, "model.consult_failed"):
                    advisor.ask(ROLE, self.context, FACTS, 4)
                self.assertEqual(exchange.call_count, 1)
                self.assertNotIn("private_error", str(advisor.records))
                self.assertEqual(self.server.calls, [])

    def test_timeout_consumes_id_late_reply_discarded(self):
        release = threading.Event()
        self.server.on_receive = lambda: release.wait(5)
        with Advice(dict(self.profile, timeout_s=1.25), ROLES, self.authorize) as advisor:
            try:
                with self.assertRaisesRegex(ValueError, "model.expired"):
                    advisor.ask(ROLE, self.context, FACTS, 4)
                with self.assertRaisesRegex(ValueError, "model.duplicate"):
                    advisor.ask(ROLE, self.context, FACTS, 4)
            finally:
                release.set()
            for _ in range(100):
                if len(self.source(self.context)) == 2:
                    break
                time.sleep(.03)
            self.assertEqual(len(self.source(self.context)), 2)
            self.assertEqual(len(self.server.calls), 1)
            self.assertTrue(all(row["proposal"] is None for row in advisor.records))

    def test_bad_upstream_and_schema_violations(self):
        with Advice(self.profile, ROLES, self.authorize) as advisor:
            malformed = [dict(model="wrong"), dict(model=None), dict(done=False), dict(done_reason="length"),
                         dict(error="private_backend_error")]
            malformed.extend(dict(message=dict(content=content)) for content in
                             ('{"room":"B","tool":"move"}', '{"room":"A","room":"B"}',
                              '{"room":"X"}', '{"room":true}', 'null', 'not-json'))
            for i, patch_fields in enumerate(malformed):
                self.server.answer = dict(GOOD, **patch_fields)
                context = dict(self.context, call_id=f"bad{i}")
                with self.subTest(i=i), self.assertRaises(ValueError):
                    advisor.ask(ROLE, context, FACTS, 4)
                self.assertEqual(len(self.source(context)), 2)
            self.assertEqual(len(self.server.calls), len(malformed))
            self.assertNotIn("private_backend_error", str(advisor.records))
            self.assertTrue(all(r["status"] == "rejected" and r["proposal"] is None for r in advisor.records))

    def test_no_foreign_upstream_routing_or_ignored_options(self):
        for url in ("http://example.com:80", "http://127.0.0.1:80/path", "http://u:p@127.0.0.1:80",
                    "http://127.0.0.1:0", "http://127.0.0.1:65536", "http://127.0.0.1:1?secret"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Advice(dict(self.profile, url=url), ROLES, self.authorize)
            with self.assertRaises(ValueError), local_adapter(self.root, url, MODEL):
                self.fail("invalid upstream admitted")
        for edit in (dict(model="deepseek-flash"), dict(timeout_s=61), dict(options={"seed": 7}),
                     dict(think=1), dict(extra=True)):
            with self.assertRaises(ValueError):
                Advice(dict(self.profile, **edit), ROLES, self.authorize)
        with self.assertRaisesRegex(ValueError, "model.directory_in_use"), local_adapter(
                self.root, self.upstream, MODEL):
            self.fail("reused a journal")
        with Advice(dict(self.profile, model="other"), ROLES, self.authorize) as advisor:
            with self.assertRaisesRegex(ValueError, "model.route_changed"):
                advisor.ask(ROLE, self.context, FACTS, 4)
        self.assertEqual(self.server.calls, [])

    def test_tampered_adapter_receipts(self):
        exchange = mission_advice._exchange
        with Advice(self.profile, ROLES, self.authorize) as advisor:
            for i, (section, key, forged) in enumerate((
                    ("adapter", "request_id", "another"), ("adapter", "call_id", "wrong"),
                    ("adapter", "reported_model", "other"), ("adapter", "route_sha256", "a" * 64),
                    ("adapter", "provider", "llamacpp"), ("message", "role", "user"))):
                def tampered(*args):
                    status, reply = exchange(*args)
                    if args[2] == "/api/chat":
                        reply[section][key] = forged
                    return status, reply
                with self.subTest(field=key), patch.object(mission_advice, "_exchange", tampered):
                    with self.assertRaises(ValueError):
                        advisor.ask(ROLE, dict(self.context, call_id=f"forged{i}"), FACTS, 4)
            self.assertTrue(all(r["proposal"] is None for r in advisor.records))
            self.assertEqual(len(self.server.calls), 6)

    def test_no_private_content_in_proposal_or_errors(self):
        schema = dict(SCHEMA, properties=dict(room=dict(type="string")))
        roles = {ROLE: (PROMPT, schema)}
        for i, secret in enumerate(("Bearer private_text", "<think>private_text</think>", "password=private_text")):
            self.server.answer = dict(GOOD, message=dict(content=json.dumps({"room": secret})))
            with Advice(self.profile, roles, self.authorize) as advisor:
                with self.assertRaises(ValueError) as error:
                    advisor.ask(ROLE, dict(self.context, call_id=f"private{i}"), FACTS, 4)
                self.assertNotIn("private_text", str(error.exception) + str(advisor.records))
        self.assertEqual(len(self.server.calls), 3)


class ExternalRoutes(unittest.TestCase):
    """Real adapter routing and translation. Replace the transport before serving."""

    def setUp(self):
        with patch.object(sys, "path", [str(ROOT / "model_provider"), *sys.path]):
            from model_provider import provider
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = directory / "routes.json"
        self.file.write_bytes((ROOT / "model_provider/config/routes.json").read_bytes())
        self.routes = json.loads(self.file.read_bytes())
        journal = provider.ModuleJournal(directory / "events.sqlite")
        self.addCleanup(journal.close)
        self.calls = []
        self.permitted = True
        self.after_send = lambda: None
        adapter = provider.Adapter(directory, journal)
        adapter.invoke = partial(adapter.invoke, transport=self.transport)
        server = self.enterContext(provider.Server(("127.0.0.1", 0), adapter))
        worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.profile = dict(url=f"http://127.0.0.1:{server.server_port}", model="gpt-astra", timeout_s=5,
                            options=dict(temperature=0, num_predict=64), think=False)
        self.context = dict(task_id="station", trace_id="trace", request_id="request", call_id="call")

    def transport(self, provider, path, payload):
        self.calls.append((provider, path, payload))
        self.after_send()
        if provider == "anthropic":
            return dict(stop_reason="end_turn", content=[dict(type="text", text='{"room":"B"}')],
                        usage=dict(input_tokens=40, output_tokens=5))
        return dict(choices=[dict(message=dict(content='{"room":"B"}', reasoning_content="private"),
                                  finish_reason="stop")], usage=dict(prompt_tokens=40, completion_tokens=5))

    def allow_task(self, request):
        return request["context"]["task_id"] == "station" and request["revision"] == 4

    def allow_export(self, grant):
        payload = grant["payload"]
        target = self.routes["routes"][payload["model"]]
        return (self.permitted and grant["provider"] == target["provider"]
                and grant["upstream_model"] == target["model"] and grant["role"] == ROLE
                and grant["context"]["task_id"] == "station" and grant["revision"] == 4
                and payload["format"] == SCHEMA and payload["messages"][0]["content"] == PROMPT
                and json.loads(payload["messages"][1]["content"]) == FACTS
                and payload["options"]["num_predict"] == 64)

    def test_approved_routes_use_real_translators_and_alias_targets(self):
        for alias, provider, model in (("gpt-astra", "openai", "gpt-4o"),
                                       ("deepseek-flash", "deepseek", "deepseek-flash"),
                                       ("claude-sonnet-4-5", "anthropic", "claude-sonnet-4-5"),
                                       ("gemini-2.5-pro", "gemini", "gemini-2.5-pro")):
            with self.subTest(alias=alias), Advice(dict(self.profile, model=alias), ROLES, self.allow_task,
                    routes=self.routes, authorize_egress=self.allow_export) as advisor:
                self.assertEqual(advisor.ask(ROLE, dict(self.context, call_id=alias), FACTS, 4), {"room":"B"})
                row, = advisor.records
                self.assertEqual(row["usage"], {"prompt_eval_count":40, "eval_count":5})
                self.assertNotIn("reported_model", row["adapter"])
                self.assertNotIn("private", json.dumps(row))
                self.assertEqual(row["adapter"]["provider"], provider)
                self.assertEqual(row["adapter"]["upstream_model"], model)
                kind, path, payload = self.calls[-1]
                self.assertEqual((kind, path, payload["model"], payload["max_tokens"]),
                                 (provider, "/api/chat", model, 64))
                self.assertNotIn("expected_route_sha256", payload)
                self.assertNotIn("call_id", payload)
        self.assertEqual(len(self.calls), 4)

    def test_missing_or_revoked_export_scope_and_replay(self):
        with self.assertRaisesRegex(ValueError, "model.egress_denied"):
            Advice(self.profile, ROLES, self.allow_task, routes=self.routes)
        with self.assertRaisesRegex(ValueError, "model.invalid_routes"):
            Advice(self.profile, ROLES, self.allow_task, authorize_egress=self.allow_export)
        with self.assertRaisesRegex(ValueError, "model.invalid_profile"):
            Advice(dict(self.profile, options=dict(num_ctx=4096)), ROLES, self.allow_task,
                   routes=self.routes, authorize_egress=self.allow_export)
        config = dict(routes=self.routes, authorize_egress=self.allow_export)
        with Advice(self.profile, ROLES, self.allow_task, **config) as advisor:
            for i, (facts, reason) in enumerate(((dict(FACTS, private="extra"), "egress_denied"),
                                                (dict(FACTS, api_key="secret"), "sensitive_field"),
                                                (dict(FACTS, url="https://example.com"), "egress_denied"))):
                with self.assertRaisesRegex(ValueError, reason):
                    advisor.ask(ROLE, dict(self.context, call_id=f"denied-{i}"), facts, 4)
            self.assertEqual(self.calls, [])
            self.after_send = lambda: setattr(self, "permitted", False)
            with self.assertRaisesRegex(ValueError, "model.withdrawn"):
                advisor.ask(ROLE, self.context, FACTS, 4)
            self.assertIsNone(advisor.records[-1]["proposal"])
        self.permitted = True
        with Advice(self.profile, ROLES, self.allow_task, **config) as second:
            with self.assertRaisesRegex(ValueError, "model.duplicate_call"):
                second.ask(ROLE, self.context, FACTS, 4)
        self.assertEqual(len(self.calls), 1)

    def test_swap_between_health_and_post_rejected_before_contact(self):
        def policy(grant):
            changed = deepcopy(self.routes)
            changed["routes"]["gpt-astra"]["model"] = "other"
            self.file.write_text(json.dumps(changed), encoding="utf-8")
            return self.allow_export(grant)

        with Advice(self.profile, ROLES, self.allow_task, routes=self.routes, authorize_egress=policy) as advisor:
            with self.assertRaisesRegex(ValueError, "model.route_changed"):
                advisor.ask(ROLE, self.context, FACTS, 4)
            self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
