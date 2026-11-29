"""Reusable Promotional & Multi-View Showcase Video Plugin (showcase.promo_record).

Provides an opt-in, zero-motion-authority DSH Service and CLI that captures live Console /
Exploration / Calibration workbenches across multi-view camera transitions, task state changes,
and boundary alerts, producing both a 1x archival MP4 and a speed-ramped promotional MP4.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

IDENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
PLUGIN_ID = "recorder.promo-studio"
PLUGIN_VERSION = "1.0.0"
CAPABILITY = "showcase.promo_record"
PRESETS = ("campus-tour", "exploration", "calibration", "console", "passive")


def discover_browser(explicit=None):
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return str(p)
        found = shutil.which(explicit)
        if found:
            return found
    for env_key in ("EDGE_BROWSER_BIN", "CHROME_BIN"):
        if val := os.environ.get(env_key):
            if Path(val).is_file():
                return val
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        if found := shutil.which(name):
            return found
    for win_candidate in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        if Path(win_candidate).is_file():
            return win_candidate
    raise FileNotFoundError("no headless-capable Chromium/Edge browser found; pass --browser")


def discover_ffmpeg(explicit=None):
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return str(p)
        found = shutil.which(explicit)
        if found:
            return found
    if val := os.environ.get("FFMPEG_PATH"):
        if Path(val).is_file():
            return val
    if found := shutil.which("ffmpeg"):
        return found
    temp_root = Path(tempfile.gettempdir())
    for candidate in (
        temp_root / "edge-ga-calibration-video-tools/node_modules/@ffmpeg-installer/win32-x64/ffmpeg.exe",
        temp_root / "edge-ga-calibration-video-tools/node_modules/@ffmpeg-installer/linux-x64/ffmpeg",
    ):
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError("ffmpeg executable not found; set FFMPEG_PATH or pass --ffmpeg")


def validate_promo_spec(body):
    if not isinstance(body, dict):
        raise ValueError("promo_spec_not_object")
    rid = body.get("recording_id")
    if not isinstance(rid, str) or not IDENT_RE.fullmatch(rid):
        raise ValueError("invalid_recording_id")
    url = body.get("url")
    if not isinstance(url, str) or len(url) > 512:
        raise ValueError("invalid_target_url")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("invalid_target_url_origin")
    preset = body.get("preset", "campus-tour")
    if preset not in PRESETS:
        raise ValueError("invalid_promo_preset")
    width = int(body.get("width", 1600))
    height = int(body.get("height", 920))
    fps = int(body.get("capture_fps", 5))
    if not (640 <= width <= 2560 and 480 <= height <= 1600 and 1 <= fps <= 15):
        raise ValueError("invalid_capture_dimensions")
    tasks = body.get("tasks", [])
    if not isinstance(tasks, list) or len(tasks) > 16:
        raise ValueError("invalid_scripted_tasks")
    cleaned_tasks = []
    for item in tasks:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not 1 <= len(item["text"].strip()) <= 480:
            raise ValueError("invalid_scripted_task_entry")
        tid = item.get("id")
        if tid is not None and (not isinstance(tid, str) or not IDENT_RE.fullmatch(tid)):
            raise ValueError("invalid_scripted_task_id")
        cleaned_tasks.append({
            "id": tid,
            "text": item["text"].strip(),
            "chapter": str(item.get("chapter") or "")[:120],
            "choreograph": bool(item.get("choreograph", True)),
            "timeout_s": int(item.get("timeout_s", body.get("timeout_s", 900))),
        })
    return {
        "recording_id": rid,
        "url": url,
        "preset": preset,
        "title": str(body.get("title") or "Edge Agent ROS · 自主智能体全链路实录")[:120],
        "subtitle": str(body.get("subtitle") or "DSH 物理/认知双轨安全架构 · 实时多视角导播")[:160],
        "width": width,
        "height": height,
        "capture_fps": fps,
        "cruise_speedup": float(body.get("cruise_speedup", 5.5)),
        "highlight_speedup": float(body.get("highlight_speedup", 1.25)),
        "timeout_s": int(body.get("timeout_s", 900)),
        "duration_s": int(body.get("duration_s", 20)),
        "task_id": str(body.get("task_id") or "")[:96],
        "keep_raw_frames": bool(body.get("keep_raw_frames", False)),
        "tasks": cleaned_tasks,
    }


def manage_registry(plugin_root, endpoint, action):
    """Register, drain, enable, or remove recorder.promo-studio via managed RuntimeRelease."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
    import plugin_manager

    root = Path(plugin_root)
    expected = {
        "schema_version": 1,
        "id": PLUGIN_ID,
        "version": PLUGIN_VERSION,
        "endpoint": endpoint,
        "provides": [CAPABILITY],
        "requires": [],
        "draining": action == "drain",
    }
    old, revision = plugin_manager.RuntimeRelease.installed(root / "runtime", PLUGIN_ID)
    if old and {**old, "draining": expected["draining"]} != expected:
        raise ValueError("existing recorder.promo-studio belongs to another endpoint or version")
    unchanged = (old is None and action in ("remove", "drain")) or (old is not None and action == "ensure")
    if unchanged or (action != "remove" and old == expected):
        return {"action": "unchanged", "service": CAPABILITY, "plugin_id": PLUGIN_ID}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / (PLUGIN_ID + ".json")
        path.write_text(json.dumps(expected), encoding="utf-8")
        op = "promo-recorder-" + uuid.uuid4().hex[:16]
        req = argparse.Namespace(
            kind="runtime", root=root, id=PLUGIN_ID, definition=path,
            action="remove" if action == "remove" else "publish", expect=revision,
            cases=None, trace_id=op, parent_event_id=None, request_id=op,
        )
        return plugin_manager.change(req)


class PromoStudio:
    """Thread-safe lifecycle manager for live promotional recording sessions."""

    def __init__(self, state_root, *, browser=None, ffmpeg=None, node_bin="node", runner=None):
        self.root = Path(state_root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.browser = browser
        self.ffmpeg = ffmpeg
        self.node_bin = node_bin
        self.runner = runner
        self.lock = threading.RLock()
        self.draining = False
        self.sessions = {}

    def health(self):
        with self.lock:
            active = sum(1 for s in self.sessions.values() if s["status"] == "ACTIVE")
            return {
                "status": "ok",
                "plugin_id": PLUGIN_ID,
                "version": PLUGIN_VERSION,
                "service": CAPABILITY,
                "draining": self.draining,
                "active_count": active,
                "total_sessions": len(self.sessions),
            }

    def set_draining(self, draining):
        with self.lock:
            self.draining = bool(draining)
            return self.health()

    def start(self, body):
        spec = validate_promo_spec(body)
        rid = spec["recording_id"]
        spec_digest = hashlib.sha256(
            json.dumps(spec, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        with self.lock:
            existing = self.sessions.get(rid)
            if existing is not None:
                if existing["spec_digest"] != spec_digest:
                    raise ValueError("recording_id_conflict")
                return self.status(rid)
            if self.draining:
                raise RuntimeError("promo_recorder_draining")
            out_dir = self.root / rid
            out_dir.mkdir(parents=True, exist_ok=True)
            stop_file = out_dir / ".stop-signal"
            stop_file.unlink(missing_ok=True)
            full_spec = {
                **spec,
                "out_dir": str(out_dir),
                "stop_file": str(stop_file),
                "browser": discover_browser(self.browser) if self.runner is None else (self.browser or "mock-browser"),
                "ffmpeg": discover_ffmpeg(self.ffmpeg) if self.runner is None else (self.ffmpeg or "mock-ffmpeg"),
            }
            spec_path = out_dir / "spec.json"
            spec_path.write_text(json.dumps(full_spec, ensure_ascii=False, indent=2), encoding="utf-8")
            entry = {
                "recording_id": rid,
                "spec": spec,
                "spec_digest": spec_digest,
                "status": "ACTIVE",
                "started_at": time.time(),
                "ended_at": None,
                "out_dir": str(out_dir),
                "stop_file": str(stop_file),
                "error": None,
                "manifest": None,
            }
            self.sessions[rid] = entry
            thread = threading.Thread(target=self._execute, args=(rid, spec_path), daemon=True)
            entry["_thread"] = thread
            thread.start()
            return self.status(rid)

    def _execute(self, rid, spec_path):
        try:
            if self.runner is not None:
                manifest = self.runner(json.loads(spec_path.read_text(encoding="utf-8")))
            else:
                director = Path(__file__).with_name("promo_director.cjs")
                proc = subprocess.run(
                    [self.node_bin, str(director), "--spec", str(spec_path)],
                    capture_output=True, text=True, check=False,
                )
                if proc.returncode != 0:
                    raise RuntimeError((proc.stderr or proc.stdout or f"director exited {proc.returncode}")[-800:])
                manifest_path = Path(self.sessions[rid]["out_dir"]) / "promo-manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            with self.lock:
                self.sessions[rid].update(status="FINISHED", ended_at=time.time(), manifest=manifest)
        except Exception as exc:
            with self.lock:
                self.sessions[rid].update(status="FAILED", ended_at=time.time(), error=str(exc)[:600])

    def stop(self, rid):
        with self.lock:
            entry = self.sessions.get(rid)
            if entry is None:
                raise KeyError(rid)
            stop_path = Path(entry["stop_file"])
            stop_path.write_text("stop\n", encoding="utf-8")
            thread = entry.get("_thread")
        if thread is not None:
            thread.join(timeout=60)
        return self.status(rid)

    def status(self, rid):
        with self.lock:
            entry = self.sessions.get(rid)
            if entry is None:
                raise KeyError(rid)
            return {
                "recording_id": rid,
                "plugin_id": PLUGIN_ID,
                "status": entry["status"],
                "preset": entry["spec"]["preset"],
                "source_url": entry["spec"]["url"],
                "started_at": entry["started_at"],
                "ended_at": entry["ended_at"],
                "out_dir": entry["out_dir"],
                "error": entry["error"],
                "manifest": entry["manifest"],
            }


class PromoHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _reply(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = urlsplit(self.path).path.strip("/")
        if path == "health":
            return self._reply(200, self.server.studio.health())
        parts = path.split("/")
        if len(parts) == 2 and parts[0] == "promo":
            try:
                return self._reply(200, self.server.studio.status(parts[1]))
            except KeyError:
                return self._reply(404, {"error": "recording_not_found"})
        return self._reply(404, {"error": "unknown_endpoint"})

    def do_POST(self):
        path = urlsplit(self.path).path.strip("/")
        length = int(self.headers.get("Content-Length", "0"))
        if length > 262144:
            return self._reply(413, {"error": "payload_too_large"})
        body = json.loads(self.rfile.read(length)) if length > 0 else {}
        try:
            if path == "admin/drain":
                return self._reply(200, self.server.studio.set_draining(True))
            if path == "admin/enable":
                return self._reply(200, self.server.studio.set_draining(False))
            if path == "promo/start":
                return self._reply(200, self.server.studio.start(body))
            parts = path.split("/")
            if len(parts) == 3 and parts[0] == "promo" and parts[2] == "stop":
                return self._reply(200, self.server.studio.stop(parts[1]))
            return self._reply(404, {"error": "unknown_endpoint"})
        except KeyError:
            return self._reply(404, {"error": "recording_not_found"})
        except RuntimeError as exc:
            return self._reply(409, {"error": str(exc)})
        except ValueError as exc:
            code = 409 if str(exc) == "recording_id_conflict" else 422
            return self._reply(code, {"error": str(exc)})


def run_cli_record(args):
    studio = PromoStudio(args.out.parent, browser=args.browser, ffmpeg=args.ffmpeg)
    rid = args.out.name
    tasks = []
    if args.spec_file:
        raw_spec = json.loads(Path(args.spec_file).read_text(encoding="utf-8"))
        tasks = raw_spec.get("tasks", [])
    elif args.task_text:
        for idx, txt in enumerate(args.task_text):
            tasks.append({"id": f"{rid}-t{idx + 1}", "text": txt, "timeout_s": args.timeout})
    started = studio.start({
        "recording_id": rid,
        "url": args.url,
        "preset": args.preset,
        "title": args.title,
        "subtitle": args.subtitle,
        "width": args.width,
        "height": args.height,
        "capture_fps": args.fps,
        "cruise_speedup": args.cruise_speedup,
        "timeout_s": args.timeout,
        "duration_s": args.duration,
        "tasks": tasks,
    })
    thread = studio.sessions[rid]["_thread"]
    thread.join()
    final = studio.status(rid)
    if final["status"] != "FINISHED":
        raise SystemExit(f"Promo recording failed: {final['error']}")
    print(json.dumps(final["manifest"], ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve_p = sub.add_parser("serve", help="Run the showcase.promo_record HTTP service")
    serve_p.add_argument("--bind", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8189)
    serve_p.add_argument("--state", type=Path, default=Path("artifacts/recordings/promo"))
    serve_p.add_argument("--browser", default=None)
    serve_p.add_argument("--ffmpeg", default=None)

    reg_p = sub.add_parser("registry", help="Manage runtime plugin registration")
    reg_p.add_argument("action", choices=("ensure", "enable", "drain", "remove"))
    reg_p.add_argument("endpoint")
    reg_p.add_argument("--root", type=Path, default=Path("./plugins"))

    rec_p = sub.add_parser("record", help="Execute a one-shot promotional multi-view recording")
    rec_p.add_argument("--url", required=True)
    rec_p.add_argument("--out", type=Path, required=True)
    rec_p.add_argument("--preset", choices=PRESETS, default="campus-tour")
    rec_p.add_argument("--title", default="Edge Agent ROS · 大型校园长程自主导航实录")
    rec_p.add_argument("--subtitle", default="LingAo LAUGV-50C · DSH 架构 · 多站走廊接力与边界上报")
    rec_p.add_argument("--task-text", action="append", default=[])
    rec_p.add_argument("--spec-file", type=Path, default=None)
    rec_p.add_argument("--width", type=int, default=1600)
    rec_p.add_argument("--height", type=int, default=920)
    rec_p.add_argument("--fps", type=int, default=5)
    rec_p.add_argument("--cruise-speedup", type=float, default=5.5)
    rec_p.add_argument("--timeout", type=int, default=900)
    rec_p.add_argument("--duration", type=int, default=20)
    rec_p.add_argument("--browser", default=None)
    rec_p.add_argument("--ffmpeg", default=None)

    args = parser.parse_args()
    if args.command == "serve":
        studio = PromoStudio(args.state, browser=args.browser, ffmpeg=args.ffmpeg)
        server = ThreadingHTTPServer((args.bind, args.port), PromoHandler)
        server.studio = studio
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    elif args.command == "registry":
        print(json.dumps(manage_registry(args.root, args.endpoint, args.action), ensure_ascii=False))
    elif args.command == "record":
        run_cli_record(args)


if __name__ == "__main__":
    main()
