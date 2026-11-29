"""SDD-064 AC-6 contract tests for the reusable showcase.promo_record plugin."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from task_recorder.promo_studio import (
    CAPABILITY,
    PLUGIN_ID,
    PromoHandler,
    PromoStudio,
    manage_registry,
    validate_promo_spec,
)


def _http_json(url, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    with urlopen(req, timeout=4.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


class PromoRecorderPluginTest(unittest.TestCase):
    def test_spec_validation_rejects_bad_urls_ids_and_dimensions(self):
        valid = validate_promo_spec({
            "recording_id": "campus-promo-01",
            "url": "http://127.0.0.1:8912/exploration-mission.html",
            "preset": "campus-tour",
            "tasks": [{"id": "nav-1", "text": "依次前往校园前广场、八道运动场入口"}],
        })
        self.assertEqual(valid["recording_id"], "campus-promo-01")
        self.assertEqual(len(valid["tasks"]), 1)

        for bad in (
            {"recording_id": "../escape", "url": "http://127.0.0.1:8912"},
            {"recording_id": "ok-1", "url": "file:///etc/passwd"},
            {"recording_id": "ok-1", "url": "http://user:pass@127.0.0.1:8912"},
            {"recording_id": "ok-1", "url": "http://127.0.0.1:8912", "preset": "unknown"},
            {"recording_id": "ok-1", "url": "http://127.0.0.1:8912", "width": 200},
        ):
            with self.assertRaises(ValueError):
                validate_promo_spec(bad)

    def test_http_service_idempotency_draining_stop_and_managed_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            def fake_runner(spec):
                stop_file = Path(spec["stop_file"])
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not stop_file.exists():
                    time.sleep(0.03)
                return {
                    "schema_version": 1,
                    "plugin_id": PLUGIN_ID,
                    "recording_id": spec["recording_id"],
                    "preset": spec["preset"],
                    "frame_count": 42,
                    "videos": {
                        "promo_cut": {"file": "task-promo.mp4", "bytes": 1024, "sha256": "1" * 64},
                        "full_archive": {"file": "task-full.mp4", "bytes": 2048, "sha256": "2" * 64},
                    },
                }

            studio = PromoStudio(tmp_path / "recordings", runner=fake_runner)
            server = ThreadingHTTPServer(("127.0.0.1", 0), PromoHandler)
            server.studio = studio
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                code, health = _http_json(f"{base}/health")
                self.assertEqual(code, 200)
                self.assertEqual(health["service"], CAPABILITY)
                self.assertFalse(health["draining"])

                req_body = {
                    "recording_id": "run-01",
                    "url": "http://127.0.0.1:8912/exploration-mission.html",
                    "preset": "campus-tour",
                }
                _, s1 = _http_json(f"{base}/promo/start", req_body)
                # Idempotent replay with identical payload returns same session
                _, s2 = _http_json(f"{base}/promo/start", req_body)
                self.assertEqual(s1["recording_id"], s2["recording_id"])

                # Conflicting payload under same recording_id returns HTTP 409
                with self.assertRaises(HTTPError) as ctx_conflict:
                    _http_json(f"{base}/promo/start", {**req_body, "preset": "console"})
                self.assertEqual(ctx_conflict.exception.code, 409)

                # Draining blocks new sessions while letting run-01 finish cleanly
                _, drained = _http_json(f"{base}/admin/drain", {})
                self.assertTrue(drained["draining"])
                with self.assertRaises(HTTPError) as ctx_drain:
                    _http_json(f"{base}/promo/start", {**req_body, "recording_id": "run-02"})
                self.assertEqual(ctx_drain.exception.code, 409)

                _, stopped = _http_json(f"{base}/promo/run-01/stop", {})
                self.assertEqual(stopped["status"], "FINISHED")
                self.assertEqual(stopped["manifest"]["frame_count"], 42)

                _, reenabled = _http_json(f"{base}/admin/enable", {})
                self.assertFalse(reenabled["draining"])
            finally:
                server.shutdown()
                server.server_close()

            # Verify RuntimeRelease publication, draining, and removal in isolated plugin directory
            plugin_dir = tmp_path / "plugins"
            (plugin_dir / "runtime").mkdir(parents=True)
            pub = manage_registry(plugin_dir, f"{base}/promo/start", "ensure")
            self.assertEqual(pub["id"], PLUGIN_ID)
            installed = json.loads((plugin_dir / "runtime" / f"{PLUGIN_ID}.json").read_text(encoding="utf-8"))
            self.assertEqual(installed["provides"], [CAPABILITY])
            self.assertFalse(installed["draining"])

            manage_registry(plugin_dir, f"{base}/promo/start", "drain")
            drained_file = json.loads((plugin_dir / "runtime" / f"{PLUGIN_ID}.json").read_text(encoding="utf-8"))
            self.assertTrue(drained_file["draining"])

            manage_registry(plugin_dir, f"{base}/promo/start", "remove")
            self.assertFalse((plugin_dir / "runtime" / f"{PLUGIN_ID}.json").exists())


if __name__ == "__main__":
    unittest.main()
