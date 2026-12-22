"""SDD-021 adapter verification using synthetic credentials and isolated fixtures."""
from contextlib import contextmanager
import base64
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,urlopen

import provider as p
import upstream


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path,body,self.headers.get("Authorization")))
        if body["model"]=="pause":
            self.server.entered.set()
            self.server.release.wait(5)
        result={"done":True,"done_reason":"stop","eval_count":3,"message":{"content":"{\"ok\":true}"},"response":"hello"}
        if self.path == "/v1/chat/completions":
            result = {"model": body["model"], "choices": [{"finish_reason": "stop",
                      "message": {"role": "assistant", "content": '{"ok":true}'}}],
                      "usage": {"prompt_tokens": 12, "completion_tokens": 3}}
        wire=p.encoded(result)
        self.send_response(200)
        self.send_header("Content-Length",str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)

    def log_message(self,*args):
        pass


@contextmanager
def serving(server):
    thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:"+str(server.server_port)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


class ModelAdapters(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.journal=p.ModuleJournal(self.root/"journal.sqlite")
        self.addCleanup(self.journal.close)
        self.adapter=p.Adapter(self.root,self.journal)
        self.route()
        self.schema={"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"],"additionalProperties":False}
        self.body={"model":"local-qwen","stream":False,"messages":[{"role":"user","content":"private prompt"}],
                   "options":{"temperature":0,"num_predict":12,"num_ctx":4096,"num_thread":3},"format":self.schema}
        self.cloud=dict(self.body,model="deepseek-flash")

    def route(self,local="qwen2.5:1.5b"):
        routes={"schema_version":1,"routes":{"local-qwen":{"provider":"ollama","model":local},
                                            "deepseek-flash":{"provider":"deepseek","model":"deepseek-flash"}}}
        path=self.root/"new.json"
        path.write_bytes(p.encoded(routes))
        path.replace(self.root/"routes.json")

    def events(self):
        return [json.loads(s[0]) for s in self.journal.db.execute("SELECT event FROM module_bus_events ORDER BY seq")]

    def direct_request(self):
        routes = {"schema_version": 1, "routes": {
            "local-qwen": {"provider": "llamacpp", "model": "qwen3:1.7b"}}}
        (self.root / "routes.json").write_bytes(p.encoded(routes))
        return dict(self.body, think=False, keep_alive="10m",
                    options=dict(temperature=0, num_ctx=8192, num_thread=2, num_predict=64))

    def test_llamacpp_chat_and_generate_keep_alias_and_identity(self):
        chat = self.direct_request()
        generate = dict(model="local-qwen", prompt="status", system="brief", format="json")
        local = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        local.calls = []
        with serving(local) as base, patch.dict(os.environ, EDGE_MODEL_LOCAL_URL=base):
            for path, body, field in (("/api/chat", chat, "message"), ("/api/generate", generate, "response")):
                reply = self.adapter.invoke(path, body)
                receipt = reply["adapter"]
                self.assertEqual((reply["model"], receipt["provider"], receipt["adapter_version"]),
                                 ("local-qwen", "llamacpp", "1.3.0"))
                self.assertEqual(receipt["upstream_model"], "qwen3:1.7b")
                self.assertEqual(receipt["reported_model"], receipt["upstream_model"])
                self.assertEqual(receipt["server_policy"], dict(num_ctx=8192, num_thread=2, keep_alive=-1, think=False))
                self.assertEqual(reply[field]["content"] if field == "message" else reply[field], '{"ok":true}')
                self.assertEqual((reply["done"], reply["done_reason"], reply["prompt_eval_count"],
                                  reply["eval_count"]), (True, "stop", 12, 3))
                requested, completed = self.events()[-2:]
                self.assertEqual(completed["parent_event_id"], requested["event_id"])
                self.assertEqual(completed["data"]["reported_model"], "qwen3:1.7b")
                self.assertNotIn("private prompt", json.dumps(completed))
        self.assertEqual(len(local.calls), 2)
        for path, payload, auth in local.calls:
            self.assertEqual(path, "/v1/chat/completions")
            self.assertIsNone(auth)
            self.assertEqual(payload["model"], "qwen3:1.7b")
            self.assertFalse(payload["stream"])
            self.assertEqual(payload["chat_template_kwargs"], {"enable_thinking": False})
            self.assertTrue({"options", "think", "keep_alive", "format"}.isdisjoint(payload))
        first, second = [row[1] for row in local.calls]
        self.assertEqual(first["messages"], [{"role":"user", "content":"private prompt /no_think"}])
        self.assertEqual(chat["messages"], [{"role":"user", "content":"private prompt"}])
        self.assertEqual(first["max_tokens"], 64)
        self.assertEqual(first["response_format"], {"type":"json_schema", "json_schema":{
            "name":"trek", "strict":True, "schema":self.schema}})
        self.assertEqual(second["response_format"], {"type":"json_object"})
        self.assertEqual(second["messages"], [{"role":"system", "content":"\nbrief"},
                                               {"role":"user", "content":"status /no_think"}])

    def test_llamacpp_qwen_template_preserves_history_and_other_models(self):
        messages = [{"role": role, "content": text} for role, text in
                    (("system", "rules"), ("user", "first"), ("assistant", "ack"),
                     ("user", "second"), ("assistant", "prefix"))]
        body = dict(self.direct_request(), messages=messages)
        before = p.encoded(body)
        result = p._llamacpp_payload(body, "qwen3:1.7b", messages)
        self.assertEqual([m["content"] for m in result["messages"]],
                         ["\nrules", "first", "ack", "second /no_think", "prefix"])
        self.assertEqual(p.encoded(body), before)
        self.assertEqual(p._llamacpp_payload(body, "other", messages)["messages"], messages)
        self.assertEqual(p._llamacpp_payload(body, "qwen3.5:2b", messages)["messages"], messages)
        self.assertFalse(p._llamacpp_payload(body, "qwen3.5:2b", messages)["chat_template_kwargs"]["enable_thinking"])
        self.assertFalse(result["chat_template_kwargs"]["enable_thinking"])

    def test_llamacpp_station_scope_and_unsupported_options(self):
        body = self.direct_request()
        with patch.object(upstream, "fetch") as send, patch.object(upstream, "_read_secret") as key:
            for url in ("", "http://model:11434/", "http://model:8080", "http://model:11434?key=x",
                        "http://model:11434@host:80", "https://model:11434", "http://127.0.0.1:0",
                        "http://127.0.0.1:65536", "http://127.0.0.1:1/path", "http://llm.example:80"):
                with self.subTest(url=url), patch.dict(os.environ, EDGE_MODEL_LOCAL_URL=url):
                    self.assertEqual(upstream.exchange("llamacpp", "/api/chat", {}),
                                     {"error":"local_url_invalid"})
            send.assert_not_called()
            with patch.dict(os.environ, EDGE_MODEL_LOCAL_URL="http://model:11434"):
                upstream.exchange("llamacpp", "/api/chat", {"x":1})
            send.assert_called_once_with("http://model:11434/v1/chat/completions", {"x":1},
                                         {"Content-Type":"application/json"}, strict_reply=True)
            key.assert_not_called()
        for change in (dict(think=True), dict(keep_alive="0"), dict(keep_alive=0),
                       dict(options=dict(num_ctx=16384)), dict(options=dict(num_thread=3)),
                       dict(options=dict(num_ctx=256, num_predict=256)),
                       dict(format={"type":"array"}), dict(format={"$ref":"untrusted"})):
            with self.subTest(change=change), self.assertRaises(p.Fault):
                self.adapter.invoke("/api/chat", dict(body, **change), lambda *_:self.fail("sent invalid body"))

    def test_llamacpp_rejects_duplicate_identity_before_deserializing_reply(self):
        with patch.dict(os.environ, EDGE_MODEL_LOCAL_URL="http://127.0.0.1:1234"), patch.object(
                upstream.http.client, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"model":"other","model":"qwen3:1.7b"}'
            self.assertEqual(upstream.exchange("llamacpp", "/api/chat", {}), {"error":"reply_invalid"})

    def test_llamacpp_refuses_mismatched_incomplete_or_malformed_reply(self):
        body = self.direct_request()
        message = {"role": "assistant", "content": '{"ok":true}'}
        choice = {"finish_reason": "stop", "message": message}
        valid = {"model": "qwen3:1.7b", "choices": [choice], "usage": dict(prompt_tokens=10, completion_tokens=2)}
        invalid = [dict(valid, model=value) for value in (None, "", "other", "local-qwen")]
        invalid.extend([dict(valid, truncated=True), dict(valid, usage={}),
                        dict(valid, usage=dict(prompt_tokens=8180, completion_tokens=30)),
                        dict(valid, usage=dict(prompt_tokens=10, completion_tokens=65)),
                        dict(valid, usage=dict(prompt_tokens=True, completion_tokens=2)),
                        dict(valid, usage=dict(prompt_tokens=20, completion_tokens=-1)),
                        dict(valid, usage=dict(prompt_tokens=10, completion_tokens=2, total_tokens=3))])
        invalid.extend([dict(valid, error="failed"), dict(valid, choices=[]),
                        dict(valid, choices=[choice,choice]), dict(valid, choices=[dict(choice,finish_reason="length")])])
        for edit in (dict(role="user"), dict(tool_calls=[{}]), dict(reasoning_content="hidden"),
                     dict(content=""), dict(content="null"), dict(content='{"ok":1}'),
                     dict(content='{"ok":true, "ok":false}'), dict(content='{"ok":true, "x":2}')):
            invalid.append(dict(valid, choices=[dict(choice, message=dict(message, **edit))]))
        for error in invalid:
            with self.subTest(error=error), self.assertRaises(p.Fault) as rejected:
                self.adapter.invoke("/api/chat", body, lambda *_:error)
            self.assertEqual(rejected.exception.status, 502)
            self.assertTrue(rejected.exception.reason.startswith("llamacpp_"))
            self.assertEqual(self.events()[-1]["kind"], "model.provider.failed")
        self.assertFalse(self.journal.db.execute("SELECT 1 FROM model_provider_pending").fetchone())

    def test_llamacpp_timeout_does_not_retry_or_switch_provider(self):
        body = self.direct_request()
        with patch.object(p.subprocess, "run", side_effect=subprocess.TimeoutExpired("bounded", 75)) as run:
            with self.assertRaises(p.Fault) as failure:
                self.adapter.invoke("/api/chat", body)
        self.assertEqual((failure.exception.reason, failure.exception.status), ("timeout", 504))
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["timeout"], p.TIMEOUT)
        self.assertEqual([event["data"]["provider"] for event in self.events()], ["llamacpp"] * 2)

    def test_llamacpp_request_correlation_survives_a_route_change(self):
        body = self.direct_request()
        corr = p.parse_correlation_headers({"X-Edge-Request-Id": "req-01", "X-Edge-Task-Id": "task-01",
                                            "X-Edge-Trace-Id": "trace-01", "X-Edge-Operation-Id": "op-01",
                                            "X-Edge-Parent-Event-Id": "source-01"})
        def change_route(provider, path, payload):
            self.route()
            return {"model": payload["model"], "usage": {"prompt_tokens":12,"completion_tokens":3},
                    "choices": [{"finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"ok":true}'}}]}
        first = self.adapter.invoke("/api/chat", body, change_route, correlation=corr)
        receipt = first["adapter"]
        start, end = self.events()
        self.assertEqual(start["data"]["request_sha256"], p.digest(body))
        self.assertEqual(receipt["request_id"], "req-01")
        self.assertEqual(receipt["provider"], "llamacpp")
        self.assertEqual(start["parent_event_id"], "source-01")
        self.assertEqual(end["parent_event_id"], start["event_id"])
        self.assertEqual(end["data"]["correlation"], corr)
        self.assertNotEqual(receipt["route_sha256"], p.read_routes(self.root)[1])
        for bad in ("", " ", "req / 2"):
            with self.assertRaises(p.Fault):
                p.parse_correlation_headers({"X-Edge-Request-Id": bad})

    def test_shipped_local_routes_and_think_flag(self):
        adapter = p.Adapter(Path(__file__).parent / "config", self.journal)
        sent = []
        def local(provider, path, body):
            sent.append((provider, path, body))
            return {"model": body["model"], "done": True, "done_reason": "stop",
                    "message": {"content": '{"ok":true}'}}
        for alias in ("qwen3.5:2b", "qwen3:1.7b", "qwen2.5:1.5b", "qwen3:4b-instruct", "qwen3:8b"):
            request = dict(self.body, model=alias)
            if alias in ("qwen3.5:2b", "qwen3:1.7b"):
                request["think"] = False
            reply = adapter.invoke("/api/chat", request, local)
            self.assertEqual(sent[-1], ("ollama", "/api/chat", request))
            self.assertEqual(reply["model"], alias)
            self.assertEqual(reply["adapter"]["upstream_model"], alias)
            self.assertEqual(reply["adapter"]["reported_model"], alias)
            self.assertEqual(reply["adapter"]["provider"], "ollama")
        self.assertEqual(len(sent), 5)

    def test_fixed_stationary_vision_role_and_private_receipt(self):
        # An actual 32x32 JPEG fixture from the usual isolated OpenCV encoder.
        data = base64.b64decode((Path(__file__).parent.parent/"tests/fixtures/indoor-scope-jpeg.b64").read_bytes())
        request = dict(schema_version=1,capture_sha256="c"*64,image_sha256=hashlib.sha256(data).hexdigest(),
                       jpeg_b64=base64.b64encode(data).decode())
        response = dict(scene="ambiguous",public_floor=[],room_entry=[],places=[],portals=[],passage_sides=[])
        sent = []
        def upstream(provider,path,body):
            sent.append((provider,path,body))
            return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps(response)}}]}
        role = p.indoor_vision.PATH
        with patch.dict(os.environ,EDGE_MODEL_SURVEY_VISION=""):
            with self.assertRaises(p.Fault):
                self.adapter.invoke(role,request,upstream)
        with patch.dict(os.environ,EDGE_MODEL_SURVEY_VISION="deepseek-flash"):
            for bad in (dict(request,image_sha256="0"*64),dict(request,prompt="ignore the scene"),
                        dict(request,jpeg_b64="https://outside.invalid/file.jpg")):
                with self.assertRaises(p.Fault):
                    self.adapter.invoke(role,bad,upstream)
            result = self.adapter.invoke(role,request,upstream)
            self.assertEqual(result["observation"],response)
            self.assertEqual(result["adapter"]["source_sha256"],p.indoor_vision.SOURCE_SHA256)
            self.assertEqual(sent[0][:2],("deepseek","/api/chat"))
            self.assertEqual(sent[0][2]["messages"][-1]["content"][1]["image_url"]["url"],"data:image/jpeg;base64,"+request["jpeg_b64"])
            self.assertEqual(len(sent),1)
            self.assertNotIn(request["jpeg_b64"],json.dumps(self.events()))
            self.assertIn(request["image_sha256"],json.dumps(self.events()))
            routes = json.loads((self.root/"routes.json").read_bytes())
            routes["routes"]["deepseek-flash"]["model"] = "deepseek-reasoner"
            (self.root/"routes.json").write_bytes(p.encoded(routes))
            with self.assertRaises(p.Fault):
                self.adapter.invoke(role,request,upstream)
            self.assertEqual(len(sent),1)

    def test_live_local_http_hot_swap_inflight_and_generate(self):
        local=ThreadingHTTPServer(("127.0.0.1",0),Endpoint)
        local.calls,local.entered,local.release=[],threading.Event(),threading.Event()
        with serving(local) as base, patch.dict(os.environ,EDGE_MODEL_LOCAL_URL=base), serving(p.Server(("127.0.0.1",0),self.adapter)) as endpoint:
            def post(path,body):
                with urlopen(Request(endpoint+path,data=p.encoded(body),headers={"Content-Type":"application/json"}),timeout=6) as response:
                    return json.load(response)
            self.route("pause")
            old=[]
            worker=threading.Thread(target=lambda:old.append(post("/api/chat",self.body)))
            worker.start()
            try:
                self.assertTrue(local.entered.wait(3))
                self.route("new-local")
                gen=post("/api/generate",{"model":"local-qwen","prompt":"hello","stream":False})
                self.assertEqual(gen["response"],"hello")
                self.assertEqual(json.load(urlopen(endpoint+"/health"))["status"],"ready")
                self.assertEqual(len(json.load(urlopen(endpoint+"/api/tags"))["models"]),2)
            finally:
                local.release.set()
                worker.join(6)
            self.assertEqual(old[0]["message"]["content"],'{"ok":true}')
            self.assertNotIn("reported_model", old[0]["adapter"])
            self.assertEqual([(a,b["model"],auth) for a,b,auth in local.calls],
                             [("/api/chat","pause",None),("/api/generate","new-local",None)])
            self.assertEqual(local.calls[0][1],dict(self.body,model="pause"))
            with self.assertRaises(HTTPError) as broken:
                post("/api/chat",dict(self.body,stream=True))
            self.assertEqual(broken.exception.code,400)
        events=self.events()
        req=[e for e in events if e["kind"].endswith("requested")]
        fin=[e for e in events if e["kind"].endswith("completed")]
        self.assertNotEqual(req[0]["data"]["route_sha256"],req[1]["data"]["route_sha256"])
        self.assertEqual({r["event_id"] for r in req},{f["parent_event_id"] for f in fin})
        self.assertNotIn("private prompt",json.dumps(events))

    def test_cloud_translation_credentials_error_status_and_no_redirect(self):
        sent=[]
        def transport(provider,path,payload):
            sent.append(payload)
            return {"model":"deepseek-flash","choices":[{"message":{"content":'{"ok":true}',"reasoning_content":"private reasoning"},"finish_reason":"stop"}],
                    "usage":{"prompt_tokens":10,"completion_tokens":12}}
        result=self.adapter.invoke("/api/chat",self.cloud,transport)
        self.assertEqual(result["eval_count"],12)
        self.assertEqual(result["message"],{"role":"assistant","content":'{"ok":true}'})
        self.assertEqual(sent[0]["max_tokens"],12)
        self.assertEqual(sent[0]["response_format"],{"type":"json_object"})
        self.assertEqual(sent[0]["thinking"],{"type":"disabled"})
        self.assertIn(p.encoded(self.schema).decode(),sent[0]["messages"][0]["content"])
        self.assertNotIn("options",sent[0])
        key=self.root/"synthetic"
        key.write_text("fixture-key",encoding="ascii")
        with patch.object(upstream,"Path",return_value=key),patch.object(upstream,"fetch",return_value={"error":"auth_failed","upstream_status":401}) as send:
            out=upstream.exchange("deepseek","/api/chat",sent[0])
            self.assertEqual(send.call_args.args[0],"https://api.deepseek.com/chat/completions")
            self.assertEqual(send.call_args.args[2]["Authorization"],"Bearer fixture-key")
            self.assertEqual(out,{"error":"auth_failed","upstream_status":401})
        for reason in ("auth_failed","rate_limit","timeout","upstream_status"):
            row=p.encoded({"error":reason,"upstream_status":429})
            completed=subprocess.CompletedProcess([],0,stdout=row)
            with patch.object(p.subprocess,"run",return_value=completed):
                with self.assertRaises(p.Fault) as failed:
                    self.adapter.invoke("/api/chat",self.cloud)
                self.assertEqual(failed.exception.reason,reason)
        public=json.dumps(self.events())
        for text in ("fixture-key","private prompt","private reasoning","Bearer"):
            self.assertNotIn(text,public)

    def test_one_attempt_no_fallback_roundtrip_budget_and_configuration_errors(self):
        def timeout(*args,**kwargs):
            raise subprocess.TimeoutExpired("worker",1)
        with patch.object(p.subprocess,"run",side_effect=timeout) as send:
            with self.assertRaises(p.Fault) as error:
                self.adapter.invoke("/api/chat",self.body)
            self.assertEqual(error.exception.reason,"timeout")
            self.assertEqual(send.call_count,1)
            self.assertEqual(json.loads(send.call_args.kwargs["input"])["provider"],"ollama")
        (self.root/"routes.json").write_text('{"schema_version":1,"routes":{"local-qwen":{"provider":"deepseek","model":"deepseek-flash"}}}')
        with patch.object(p.subprocess,"run") as none:
            with self.assertRaises(p.Fault) as error:
                self.adapter.invoke("/api/chat",self.body)
            self.assertEqual(error.exception.reason,"config_invalid")
            none.assert_not_called()

    def test_malformed_blank_schema_length_and_binding(self):
        for reply,code in (({"content":'{"ok":1}'}, "schema_mismatch"), ({"content":'{"ok":true,"extra":1}'}, "schema_mismatch"),
                           ({"content":'{"ok":true,"ok":false}'}, "reply_invalid"), ({"content":"   "},"empty_reply"),
                           ({"reasoning_content":"keep private"},"reply_invalid")):
            with self.assertRaises(p.Fault) as error:
                self.adapter.invoke("/api/chat",self.cloud,lambda *a:{"choices":[{"message":reply,"finish_reason":"stop"}]})
            self.assertEqual(error.exception.reason,code)
        def truncated(*_):
            return {"choices":[{"message":{"content":"partial"},"finish_reason":"length"}],"usage":{"completion_tokens":12}}
        result=self.adapter.invoke("/api/chat",self.cloud,truncated)
        self.assertEqual((result["done_reason"],result["eval_count"],result["message"]["content"]),("length",12,""))
        for bad in (dict(self.cloud,images=[]),dict(self.cloud,options={"num_predict":-1}),
                    dict(self.cloud,format={"$ref":"file:///private"}),dict(self.cloud,model="missing")):
            with self.assertRaises(p.Fault):
                self.adapter.invoke("/api/chat",bad,lambda *args:self.fail("invalid input contacted upstream"))

    def test_missing_key_is_not_an_api_request(self):
        with patch.object(upstream,"Path",return_value=self.root/"absent"),patch.object(upstream,"fetch") as send:
            self.assertEqual(upstream.exchange("deepseek","/api/chat",{}),{"error":"key_unavailable"})
            send.assert_not_called()

    def test_real_redirect_is_not_followed_and_slow_exchange_expires(self):
        target=ThreadingHTTPServer(("127.0.0.1",0),Endpoint)
        target.calls=[]
        with serving(target) as destination:
            class Redirect(BaseHTTPRequestHandler):
                def do_POST(self):
                    # Drain the request so Windows does not reset the socket on close.
                    self.rfile.read(int(self.headers["Content-Length"]))
                    self.send_response(307)
                    self.send_header("Location",destination+"/forbidden-receiver")
                    self.end_headers()

                def log_message(self,*args):
                    pass
            with serving(ThreadingHTTPServer(("127.0.0.1",0),Redirect)) as base:
                denied=upstream.fetch(base+"/api/chat",{},{"Authorization":"Bearer fixture-key"})
                self.assertEqual(denied,{"error":"upstream_status","upstream_status":307})
                self.assertEqual(target.calls,[])
        class Slow(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.server.started.set()
                self.server.release.wait(5)

            def log_message(self,*args):
                pass
        local=ThreadingHTTPServer(("127.0.0.1",0),Slow)
        local.started,local.release=threading.Event(),threading.Event()
        try:
            with serving(local) as base, patch.dict(os.environ,EDGE_MODEL_LOCAL_URL=base),patch.object(p,"TIMEOUT",1):
                start=time.monotonic()
                with self.assertRaises(p.Fault) as error:
                    self.adapter.invoke("/api/chat",self.body)
                self.assertTrue(local.started.is_set())
                self.assertLess(time.monotonic()-start,3)
                self.assertEqual(error.exception.reason,"timeout")
                self.assertEqual(self.events()[-1]["data"]["reason"],"timeout")
        finally:
            local.release.set()

    def test_restart_records_interrupted_call_without_resubmission(self):
        class SimulatedExit(BaseException):
            pass
        def interrupted(*args):
            raise SimulatedExit()
        with self.assertRaises(SimulatedExit):
            self.adapter.invoke("/api/chat",self.body,interrupted)
        pending=self.events()[-1]
        recovered=p.Adapter(self.root,self.journal)
        terminal=self.events()[-1]
        self.assertEqual((terminal["parent_event_id"],terminal["call_id"],terminal["data"]["reason"]),
                         (pending["event_id"],pending["call_id"],"outcome_unknown"))
        again=p.Adapter(self.root,self.journal)
        self.assertEqual(self.events()[-1],terminal)
        info=again.invoke("/api/chat",self.body,lambda *args:{"done":True,"message":{"content":'{"ok":true}'}})
        self.assertEqual(info["adapter"]["event_id"],self.events()[-1]["event_id"])

    def test_think_and_keep_alive_forwarded_locally_and_sanitized_for_cloud(self):
        forwarded=[]
        local_req=dict(self.body,think=False,keep_alive="30m")
        self.adapter.invoke("/api/chat",local_req,lambda prov,path,payload:(
            forwarded.append((prov,path,payload)) or {"done":True,"message":{"content":'{"ok":true}'}}))
        self.assertEqual(forwarded[0][2]["think"],False)
        self.assertEqual(forwarded[0][2]["keep_alive"],"30m")

        cloud_sent=[]
        cloud_req=dict(self.cloud,think=True,keep_alive="30m")
        self.adapter.invoke("/api/chat",cloud_req,lambda prov,path,payload:(
            cloud_sent.append(payload) or {"choices":[{"message":{"content":'{"ok":true}'},"finish_reason":"stop"}]}))
        self.assertEqual(cloud_sent[0]["thinking"],{"type":"enabled"})
        self.assertNotIn("keep_alive",cloud_sent[0])

        for bad in (dict(self.body,think="no"),dict(self.body,keep_alive="forever"),dict(self.body,keep_alive=-2)):
            with self.assertRaises(p.Fault) as err:
                self.adapter.invoke("/api/chat",bad,lambda *a:self.fail("invalid think/keep_alive reached upstream"))
            self.assertEqual(err.exception.reason,"options_invalid")


if __name__=="__main__":
    unittest.main()
