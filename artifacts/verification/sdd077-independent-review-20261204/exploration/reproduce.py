"""Local SDD-077 review. Render Compose, exercise admission and run a loopback provider. No ROS or robot."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

DIRECTORY = Path(__file__).resolve().parent
ROOT = DIRECTORY.parents[3]
sys.path.insert(0, str(ROOT))
from agent import skill_workflows
from edge_contracts.service_directory import PluginUnavailable, ServiceSnapshot
from exploration.site_config import site_config
from exploration.survey_service import validate_survey_runtime_env
from exploration.survey_session import Survey, register_inprocess_endpoints, clear_inprocess_endpoints


def compose(*args):
    output = subprocess.check_output(["docker", "compose", *args, "config", "--format", "json"], cwd=ROOT)
    return json.loads(output)


class NoRoverIO:
    def __getattr__(self, name):
        raise AssertionError(f"unexpected Rover call during admission: {name}")


def exercise_catalog(work, config):
    hw = ROOT / "capabilities/hardware-autonomy"
    defaults = {x["id"]: x for p in (hw / "tools").glob("*.json") if (x := json.loads(p.read_bytes()))}
    skills = skill_workflows.catalog_view(defaults, directory=ROOT / "plugins/skills")
    survey = Survey(NoRoverIO(), config, work / "sessions.json", hw / "runtime", "http://127.0.0.1:1")
    area = "可达公共区域"
    row = survey.create("review", "review/step/1", "探索可达公共区域并建图", {}, "survey", area, defaults["survey_area"]["version"])
    survey.admit_mapping(row, {})
    assert row["status"] == "BLOCKED"
    strict = survey.create("strict", "strict/step/1", "探索可达公共区域并建图", {}, "survey", area, "3.1")
    try:
        survey.admit_mapping(strict, {})
    except ValueError as exc:
        strict_reason = str(exc)
    else:
        raise AssertionError("strict mapping unexpectedly accepted the generic site")
    try:
        ServiceSnapshot(hw / "runtime").pin("navigation.public_scope")
    except PluginUnavailable as exc:
        scope_error = exc.code
    else:
        raise AssertionError("public scope unexpectedly present")
    return {"header": "repository default catalog and site; no board state",
            "installed_tools": {k: v["version"] for k, v in defaults.items()},
            "skills": {s["id"]: {"ready": s["ready"], "missing": s["missing_tools"]} for s in skills["skills"]
                       if s["id"] in ("autonomous_exploration","scan_session")},
            "default_area_response": [row["status"], row["reason"]], "strict_with_default_site": strict_reason,
            "scope_resolution": scope_error, "site_calibration": config["calibration_id"],
            "scan_source_configured": "scan_source" in config, "survey_execution_configured": "survey_execution" in config}


def cached_release_counterexample(work):
    calls = {"v1_in_process": 0, "v2_http": 0}
    release = threading.Event()
    entered = threading.Event()
    class Replacement(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/slow":
                release.wait(9)
                return
            calls["v2_http"] += 1
            raw = b'{"implementation":"v2_http"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    def original(_body):
        calls["v1_in_process"] += 1
        return {"implementation": "v1_in_process"}

    directory = work / "registry"
    directory.mkdir()
    def publish(version, path="/echo"):
        data = {"schema_version": 1, "id": "review.provider", "version": version,
                "provides": ["review.echo"], "requires": [], "endpoint": url + path}
        (directory / "review.provider.json").write_text(json.dumps(data), encoding="utf-8")

    with ThreadingHTTPServer(("127.0.0.1", 0), Replacement) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            survey = Survey(NoRoverIO(), {}, work / "logical-tasks.json", directory, "http://127.0.0.1:1")
            register_inprocess_endpoints(url, {"/echo": original})
            publish("1.0.0")
            old_row = {"bindings": {}}
            with patch.dict(os.environ, {"EDGE_DISABLE_INPROCESS_PROVIDERS": "0"}):
                assert survey.service(old_row, "review.echo", {})["implementation"] == "v1_in_process"
                publish("2.0.0")
                new_row = {"bindings": {}}
                fast_result = survey.service(new_row, "review.echo", {})["implementation"]
            with patch.dict(os.environ, {"EDGE_DISABLE_INPROCESS_PROVIDERS": "1"}):
                external_result = survey.service({"bindings": {}}, "review.echo", {})["implementation"]
            assert new_row["bindings"]["review.echo"]["version"] == "2.0.0"
            assert fast_result == "v1_in_process" and external_result == "v2_http" and calls == {"v1_in_process": 2, "v2_http": 1}
            def slow(_):
                entered.set()
                release.wait(9)
                return {"status": "released"}
            publish("3.0.0", "/slow")
            register_inprocess_endpoints(url, {"/slow": slow})
            responses = []
            started = time.monotonic()
            worker = threading.Thread(target=lambda: responses.append(survey.service({"bindings": {}}, "review.echo", {})))
            worker.start()
            assert entered.wait(1)
            with patch.dict(os.environ, {"EDGE_DISABLE_INPROCESS_PROVIDERS": "1"}):
                try:
                    survey.service({"bindings": {}}, "review.echo", {})
                except TimeoutError:
                    pass
                else:
                    raise AssertionError("external service call did not expire")
            elapsed = time.monotonic()-started
            still_blocked = worker.is_alive()
            assert elapsed >= 4.4 and still_blocked
            release.set()
            worker.join(2)
            assert responses == [{"status":"released"}]
            return {"scenario": "reused endpoint URL, new descriptor, old registered local callable; new request",
                    "recorded_version": "2.0.0", "optimized_response": fast_result,
                    "http_response_same_address": external_result, "implementation_calls": calls,
                    "scope": "same-address version handoff without rebuilding the local handler table",
                    "bounded_http_seconds": round(elapsed, 3), "inprocess_still_blocked_at_http_timeout": still_blocked,
                    "inprocess_after_explicit_release": responses[0]}
        finally:
            release.set()
            clear_inprocess_endpoints()
            server.shutdown()
            thread.join(timeout=2)


def main():
    merged = compose("-f", "compose.hardware.yaml", "-f", "compose/orin-nx-embedded.yaml")
    direct = compose("-f", "compose/orin-nx-embedded.yaml")
    profile = compose("--project-directory", ".", "-f", "compose/orin-nx-embedded.yaml")
    control = profile["services"]["control-plane"]
    snapshot = {}
    clean_env = {k:v for k,v in os.environ.items() if not k.startswith("EDGE_")}
    clean_env["NO_PROXY"] = "127.0.0.1,localhost"
    with patch.dict(os.environ, clean_env, clear=True):
        try:
            validate_survey_runtime_env(control["environment"])
        except SystemExit as exc:
            snapshot["default_attended_gate"] = str(exc)
        else:
            raise AssertionError("generic attended profile unexpectedly opted in")
        config = site_config(ROOT / "capabilities/hardware-autonomy/site-default.json")
        config["environment"] = "hardware"
        with tempfile.TemporaryDirectory() as temporary:
            snapshot["catalog"] = exercise_catalog(Path(temporary), config)
            snapshot["provider_replacement"] = cached_release_counterexample(Path(temporary))
    snapshot["compose"] = {"documented_services": sorted(merged["services"]), "individual_services": sorted(profile["services"]),
        "documented_shares_agent_ledger": next(v["source"] for v in merged["services"]["agent"]["volumes"] if v["target"] == "/var/lib/edge-tasks") ==
                                          next(v["source"] for v in merged["services"]["control-plane"]["volumes"] if v["target"] == "/var/lib/edge-tasks"),
        "bare_single_file_missing_bind_targets": sorted(v["target"] for v in direct["services"]["control-plane"]["volumes"] if v["type"] == "bind" and not Path(v["source"]).exists()),
        "individual_storage_owners": {k: v["name"] for k,v in profile["volumes"].items() if k in ("survey-state","survey-maps","task-state","calibration-state")}}
    snapshot["evidence_scope"] = {"compose_up": False, "used_ros": False, "connected_to_robot": False,
                                  "ran_new_field_experiment": False, "test_http": "loopback only"}
    snapshot["source_sha256"] = {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in
                                 ("compose/orin-nx-embedded.yaml","scripts/embedded_control_plane.py","exploration/survey_session.py")}
    (DIRECTORY / "findings.json").write_text(json.dumps(snapshot, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    print(json.dumps(snapshot, ensure_ascii=False))


if __name__ == "__main__":
    main()
