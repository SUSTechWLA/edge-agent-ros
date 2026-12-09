"""Real Headless Chromium/Edge End-to-End Acceptance Harness for `collab-eval` (SDD-096).

Boots a live Console HTTP server serving production `console/web/*`, real SQLite `History`
populated with authentic repository events, and `console/server/collab_eval_api.py`, then drives
Microsoft Edge / Chromium via CDP from the normal Console root URL (`/#sessions` -> click `协作评测`):
  1. Verifies outdoor LAS simulation results & embedded resource metrics;
  2. Traces authentic historical task `37929cf6-66eb-4a91-b983-92fc6e277cd1` from `#collab-eval`
     into `#events` raw archive rows and `artifacts/verification/sdd090-review-20261208/known-map.json`;
  3. Verifies stratified 100-pair fixture (`+15.00 pp`, `-1.00 pp`, `20.0%` selective `+3`, `尚未运行`)
     and confirms bit-for-bit parity across Browser UI, HTTP API, Export JSON, and `analysis.collab_eval`;
  4. Verifies 0 model calls and 0 motion dispatches throughout browsing, filtering, jumping, and export.
"""
from __future__ import annotations

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "console/server") not in sys.path:
    sys.path.insert(0, str(ROOT / "console/server"))

from analysis.collab_eval import recompute_file
from collab_eval_api import dispatch_get, dispatch_post
from edge_contracts.collab_eval import evaluate_bundle
import history as console_history


class _E2EConsoleHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, state, **kwargs):
        self.state = state
        super().__init__(*args, directory=str(ROOT / "console/web"), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def _send_json(self, status: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
        wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(wire)))
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, hv)
        self.end_headers()
        self.wfile.write(wire)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        params = parse_qs(url.query, keep_blank_values=True)
        hist: console_history.History = self.state.history

        if url.path == "/api/state":
            now_s = time.time()
            return self._send_json(
                200,
                {
                    "mode": "live",
                    "session_id": "sdd096-e2e-session",
                    "utc": console_history.utc(now_s),
                    "robot_id": "edge-orin-nx",
                    "environment": "simulation",
                    "task_proxy_mode": "observe",
                    "calibration_status_available": False,
                    "exploration_mission_available": False,
                    "sources": {
                        "odom": {
                            "fresh": True,
                            "ttl_s": 2.0,
                            "age_s": 0.05,
                            "data": {"x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0, "v": 0.0, "w": 0.0, "frame": "odom"},
                        },
                        "operation": {"fresh": True, "ttl_s": 2.0, "age_s": 0.05, "data": {"state": "IDLE"}},
                    },
                },
            )
        if url.path in ("/api/sessions", "/api/review/tasks"):
            return self._send_json(
                200,
                {
                    "tasks": [
                        {
                            "id": "37929cf6-66eb-4a91-b983-92fc6e277cd1",
                            "text": "前往已点选的第二个消防栓",
                            "state": "SUCCEEDED",
                            "detail": "独立到达见证已核实",
                            "created": "2026-12-08T09:15:00Z",
                            "updated": "2026-12-08T09:15:20Z",
                        }
                    ],
                    "counts": {"all": 1, "active": 0, "succeeded": 1, "issues": 0},
                    "has_more": False,
                },
            )
        if url.path == "/api/interactions":
            return self._send_json(200, {"pending": [], "history": []})
        if url.path == "/api/campus-mission/views":
            return self._send_json(200, {"recording": "/#review"})
        if url.path == "/api/history":
            return self._send_json(200, hist.retention())
        if url.path == "/api/event-stats":
            return self._send_json(200, hist.stats({}, None))
        if url.path == "/api/events":
            filters = {
                k: params[k][0]
                for k in ("kind", "mission_id", "operation_id", "level", "source", "task_id", "trace_id", "module", "code")
                if k in params and params[k][0]
            }
            limit = int(params.get("limit", ["80"])[0])
            after = int(params["after"][0]) if "after" in params and params["after"][0] else None
            before = int(params["before"][0]) if "before" in params and params["before"][0] else None
            return self._send_json(200, hist.page(after, before, limit, filters))
        if url.path.startswith("/api/collab-eval/"):
            code, payload, extra = dispatch_get(self.state, url.path, params, hist)
            return self._send_json(code, payload, extra)
        if not url.path.startswith("/api/"):
            return super().do_GET()
        return self._send_json(404, {"error": "unknown endpoint"})

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        if url.path.startswith("/agent/"):
            self.state.motion_dispatches += 1
            return self._send_json(403, {"error": "observe_only"})
        if url.path == "/api/collab-eval/import":
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            code, payload = dispatch_post(self.state, url.path, body)
            return self._send_json(code, payload)
        return self._send_json(404, {"error": "unknown endpoint"})


def run_e2e() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        hist = console_history.History(work / "history.sqlite")
        state = SimpleNamespace(history=hist, model_calls=0, motion_dispatches=0)
        try:
            # Seed authentic raw events from `real_repo_traces.json` into Console `History`
            real_bundle = json.loads((ROOT / "collab_eval/datasets/real_repo_traces.json").read_text(encoding="utf-8"))
            snap = {"session_id": "sdd090-review-archive", "mode": "live", "sources": {}}
            for ev in real_bundle["archived_raw_events"]:
                hist.record(
                    snap,
                    kind=ev["kind"],
                    source=ev["module"],
                    detail=ev["detail"],
                    level=ev.get("level", "info"),
                    operation_id=ev.get("operation_id"),
                    data=ev.get("data") or {},
                    event_utc=ev.get("utc"),
                    trace={
                        "event_id": ev["event_id"],
                        "parent_event_id": ev.get("parent_event_id"),
                        "trace_id": ev["trace_id"],
                        "task_id": ev["task_id"],
                        "call_id": ev.get("call_id"),
                        "module": ev["module"],
                        "code": ev["code"],
                    },
                )

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(_E2EConsoleHandler, state=state))
            thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{httpd.server_port}"

            try:
                proc = subprocess.run(
                    ["node", str(ROOT / "tests/system/collab_eval_browser_driver.mjs"), base_url],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                    check=False,
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"Browser driver failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
                browser_result = json.loads(proc.stdout.strip().splitlines()[-1])

                # Verify API == Export == Offline CLI parity on both fixture and outdoor LAS simulation
                for exp_id, filename in (
                    ("fixture_stratified_recovery_100_v1", "fixture_stratified_recovery_100.json"),
                    ("sim_las_outdoor_recovery_v1", "sim_las_outdoor_recovery_v1.json"),
                ):
                    code_s, api_sum, _ = dispatch_get(state, "/api/collab-eval/summary", {"experiment_id": [exp_id]}, hist)
                    code_e, api_exp, _ = dispatch_get(state, "/api/collab-eval/export", {"experiment_id": [exp_id]}, hist)
                    cli_sum = recompute_file(ROOT / "collab_eval/datasets" / filename)
                    export_recomputed = evaluate_bundle(api_exp)
                    if code_s != 200 or code_e != 200 or api_sum != cli_sum or api_sum != export_recomputed:
                        raise RuntimeError(f"Parity mismatch on {exp_id}")

                if state.model_calls != 0 or state.motion_dispatches != 0:
                    raise RuntimeError("Read-only Console browsing triggered model calls or motion dispatches!")

                sim_report = recompute_file(ROOT / "collab_eval/datasets/sim_las_outdoor_recovery_v1.json")
                evidence = {
                    "sdd": "SDD-096",
                    "passed": True,
                    "zero_added_model_calls_during_browsing": state.model_calls == 0,
                    "zero_motion_dispatches_during_browsing": state.motion_dispatches == 0,
                    "api_export_offline_cli_parity": True,
                    "browser_e2e": browser_result,
                    "outdoor_las_simulation_summary": {
                        "experiment_id": sim_report["experiment"]["experiment_id"],
                        "sample_accounting": sim_report["sample_accounting"],
                        "primary_s2_d_minus_c_pp": sim_report["pairwise_contrasts"]["primary_s2_d_minus_c"]["empirical_diff_pp"],
                        "primary_s2_net_recoveries": sim_report["pairwise_contrasts"]["primary_s2_d_minus_c"]["net_additional_recoveries"],
                        "primary_s2_ci_status": sim_report["pairwise_contrasts"]["primary_s2_d_minus_c"]["ci"]["ci_status"],
                        "selective_trigger_savings_vs_always_d": sim_report["embedded_resource_comparison"]["selective_vs_always_savings"],
                        "unrun_groups": sim_report["unrun_groups"],
                    },
                }
                out_path = ROOT / "docs/evidence/collab-eval-acceptance.json"
                out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                return evidence
            finally:
                httpd.shutdown()
                httpd.server_close()
        finally:
            if getattr(state, "collab_eval", None) is not None:
                state.collab_eval.close()
            hist.close()


if __name__ == "__main__":
    res = run_e2e()
    print(json.dumps({"passed": res["passed"], "evidence": "docs/evidence/collab-eval-acceptance.json"}, ensure_ascii=False))
