"""Run the native Supervisor against the Survey consumer's real admission checks on loopback."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from exploration.survey_session import Survey


def get(url, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    with urlopen(Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=3) as response:
        return json.load(response)


def run(binary, preview_effect):
    root = Path(__file__).resolve().parents[2]
    calls = []
    coordinates = {"sensor": "rtk", "topic": "/rtk/gngga", "fresh": True, "age_s": 0.2,
                   "rtk": {"fix_quality": 4, "latitude": 31.27, "longitude": 121.50}}
    class Consumer(Survey):
        def create(self, key, op, text, trace, kind, target, version, **kwargs):
            return {"status": "SUCCEEDED", "operation_id": op, "kind": kind, "target": target,
                    "tool_version": version, "evidence": {"arrived": target}}

    survey = object.__new__(Consumer)
    survey.lock = threading.RLock()
    survey.rows = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, value):
            raw = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self.reply(coordinates if self.path == "/fix" else {"x": 8, "y": 2, "source": "/odom"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body["arguments"]["place"]))
            if self.path == "/navigate":
                self.reply(survey.poll("navigate", body))
            else:
                self.reply(Survey.reply(body["operation_id"], "SUCCEEDED", evidence={"mode": "route_preview"}))

    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    survey.agent = url
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd, tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        upstream = f"http://127.0.0.1:{httpd.server_port}"
        tools = Path(tmp) / "tools"
        tools.mkdir()
        for file in ["navigate-survey-place.json", "preview-survey-place.json"]:
            spec = json.loads((root / "capabilities/hardware-autonomy/tools" / file).read_text())
            if file.startswith("preview"):
                if preview_effect is None:
                    continue
                spec["effect"] = preview_effect
            spec["endpoint"] = upstream + ("/preview" if file.startswith("preview") else "/navigate")
            (tools / file).write_text(json.dumps(spec))
        proc = subprocess.Popen([str(binary), "--port", str(port), "--core-bridge-url", upstream,
                                 "--task-dir", str(Path(tmp) / "state"), "--tools-dir", str(tools),
                                 "--skills-dir", str(root / "plugins/skills")],
                                env={**os.environ, "EDGE_RTK_FRAME_URL": upstream + "/fix"})
        tasks = []
        try:
            for _ in range(100):
                try:
                    get(url + "/agent/health")
                    break
                except URLError:
                    time.sleep(0.05)
            def task(text, expected):
                tid = "navigation-contract-" + str(len(tasks))
                get(url + "/agent/tasks", {"id": tid, "text": text})
                for _ in range(100):
                    row = get(url + "/agent/tasks?id=" + tid)
                    if row["state"] in ("SUCCEEDED", "BLOCKED", "RECOVERY_REQUIRED"):
                        break
                    time.sleep(0.03)
                assert row["state"] == expected, row
                tasks.append(row)
                return row

            assert task("查询当前GPS坐标", "SUCCEEDED")["result"]["rtk"]["latitude"] == 31.27
            coordinates["fresh"] = False
            assert task("查一下当前经纬度", "BLOCKED")["result"]["code"] == "tool.gnss_unavailable"
            for text, code in json.loads((root / "tests/fixtures/sdd090-navigation-admission.json").read_text(encoding="utf-8")):
                assert task(text, "BLOCKED")["result"]["code"] == code, text
                assert not calls, (text, calls)
            for text, place in json.loads((root / "tests/fixtures/sdd090-route-questions.json").read_text(encoding="utf-8")):
                if preview_effect == "read":
                    count = len(calls)
                    task(text, "SUCCEEDED")
                    assert calls[count:] == [("/preview", place)], calls[count:]
                else:
                    assert task(text, "BLOCKED")["result"]["code"] == "planner.route_preview_only"
                    assert not calls, calls
            if preview_effect != "read":
                return {"tasks": tasks, "consumer_calls": calls, "preview_effect": preview_effect}
            assert task("开到大厅", "SUCCEEDED")["provider"] == "cpp20/navigation_intent@1.1.0"
            post = task("去大厅，到了以后报告状态", "SUCCEEDED")
            assert len(post["steps"]) == 2 and post["result"]["status"]["source"] == "/odom", post
            geo_place = "北纬31.2801,东经121.5002"
            post = task("前往" + geo_place + "，到了以后报告状态", "SUCCEEDED")
            assert post["result"]["status"]["source"] == "/odom" and "status_frame" not in post["steps"][1], post
            no_fix = task("去大厅，到达后汇报GPS坐标", "BLOCKED")
            assert no_fix["result"]["code"] == "tool.gnss_unavailable" and "navigation" in no_fix["result"], no_fix
            coordinates["fresh"] = True
            post = task("去大厅，到达后汇报GPS坐标", "SUCCEEDED")
            assert post["steps"][1]["status_frame"] == "WGS84" and post["result"]["status"]["frame"] == "WGS84", post
            assert [target for path, target in calls if path == "/navigate"] == ["大厅", "大厅", geo_place, "大厅", "大厅"], calls
            try:
                get(url + "/agent/tasks", {"id": "binding-example", "text": "去大厅",
                    "entity_binding": {"entity_id": "east", "map_id": "map", "map_revision": "r1"}})
                raise AssertionError("native Agent accepted unsupported entity binding")
            except HTTPError as exc:
                refused = json.load(exc)
                assert exc.status == 400 and refused["code"] == "supervisor.entity_binding_unsupported"
            return {"tasks": tasks, "consumer_calls": calls, "unsupported_entity_binding": refused,
                    "motion_backend": "none", "scope": "native Supervisor, real Survey task admission, synthetic RTK and tool completion"}
        finally:
            proc.terminate()
            proc.wait(timeout=8)
            httpd.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = run(args.binary, "read")
    result["without_preview"] = run(args.binary, None)
    result["unsafe_preview_descriptor"] = run(args.binary, "idempotent")
    root = Path(__file__).resolve().parents[2]
    paths = ["src/edge_core/src/agent_supervisor_main.cpp", "src/edge_core/src/agent_supervisor.hpp",
             "src/edge_core/src/core_http_bridge.hpp", "exploration/survey_session.py",
             "capabilities/hardware-autonomy/tools/navigate-survey-place.json",
             "capabilities/hardware-autonomy/tools/preview-survey-place.json", "plugins/skills/semantic-navigation.skill.json",
             "tests/system/sdd090_native_intents.py", "tests/fixtures/sdd090-route-questions.json",
             "tests/fixtures/sdd090-navigation-admission.json"]
    result["identity"] = {
        "architecture": platform.machine(),
        "compiled_binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        "source_sha256": {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in paths},
        "compiler": subprocess.check_output(["c++", "--version"], text=True).splitlines()[0],
        "image_id": os.getenv("SDD090_TEST_IMAGE_ID"),
        "flags": "-std=c++20 -O2 -Wall -Wextra -Wpedantic -lsqlite3 -ljson-c -pthread",
    }
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    count = sum(len(mode["tasks"]) for mode in (result, result["without_preview"], result["unsafe_preview_descriptor"]))
    print(f"{count} native tasks, {len(result['consumer_calls'])} consumer calls, binding admission passed")
