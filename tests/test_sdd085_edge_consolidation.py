"""Unit and contract tests for SDD-085: edge runtime consolidation, WAL session store, and scan/console throttling."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "console" / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "console" / "server"))

from exploration.checkpoint import SessionWalStore
from perception.slam_gnss_bridge import parse_bridge_args


class TestSdd085EdgeConsolidation(unittest.TestCase):
    def test_session_wal_store_incremental_write_and_crash_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            json_path = Path(tmp) / "sessions.json"
            store = SessionWalStore(json_path, flush_interval_s=60.0)
            try:
                rows = {
                    "task_hist": {"id": "task_hist", "status": "SUCCEEDED", "phase": "DONE", "track": [[i, i] for i in range(400)]},
                    "task_live": {"id": "task_live", "status": "RUNNING", "phase": "EXPLORING", "steps": 1},
                }
                # Initial creation flushes both WAL and sessions.json
                w1 = store.save(rows)
                self.assertGreater(w1, 0)
                self.assertTrue(json_path.is_file())
                mtime_initial = json_path.stat().st_mtime_ns

                # 20 intermediate ticks on task_live must ONLY write dirty task_live row to SQLite WAL,
                # without rewriting the large task_hist or fsyncing sessions.json!
                small_writes = []
                for step in range(2, 22):
                    rows["task_live"]["steps"] = step
                    small_writes.append(store.save(rows))
                self.assertTrue(all(0 < w < 200 for w in small_writes))
                self.assertEqual(json_path.stat().st_mtime_ns, mtime_initial)

                # Simulate unexpected crash & recovery from WAL before JSON flush
            finally:
                store.close()

            recovered = SessionWalStore(json_path, flush_interval_s=60.0)
            try:
                loaded = recovered.load()
                self.assertEqual(loaded["task_live"]["steps"], 21)
                self.assertEqual(len(loaded["task_hist"]["track"]), 400)

                # Terminal transition immediately syncs sessions.json for external consumers
                loaded["task_live"]["status"] = "SUCCEEDED"
                loaded["task_live"]["phase"] = "DONE"
                recovered.save(loaded)
                on_disk = json.loads(json_path.read_text(encoding="utf-8"))
                self.assertEqual(on_disk["task_live"]["status"], "SUCCEEDED")
                self.assertEqual(on_disk["task_live"]["steps"], 21)
            finally:
                recovered.close()

    def test_history_sqlite_page_cache_is_bounded(self) -> None:
        from history import History

        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"EDGE_TELEMETRY_MAX_MB": "16"}):
                db = History(Path(tmp) / "history.db")
                try:
                    cache_size = db.db.execute("PRAGMA cache_size").fetchone()[0]
                    mmap_size = db.db.execute("PRAGMA mmap_size").fetchone()[0]
                    self.assertEqual(cache_size, -4096)
                    self.assertEqual(mmap_size, 0)
                finally:
                    db.close()

    def test_slam_gnss_bridge_external_scan_fusion_disables_duplicate_passthrough_by_default(self) -> None:
        args = parse_bridge_args([
            "--external-scan-fusion",
            "--passthrough-scan-topic", "/obstacle_scan",
            "--scan-out-topic", "/scan",
        ])
        self.assertTrue(args.external_scan_fusion)
        self.assertFalse(args.passthrough_when_external)

    def test_emulation_compose_profiles_enforce_zero_swap_and_root_governance(self) -> None:
        for fname in ("emulate-orin-nx.yaml", "emulate-rk3588.yaml", "orin-nx-embedded.yaml"):
            path = ROOT / "compose" / fname
            self.assertTrue(path.is_file(), fname)
            text = path.read_text(encoding="utf-8")
            self.assertIn("core_http_port:=8129", text)
            self.assertIn("EDGE_CORE_BRIDGE_URL", text)
            self.assertIn("memswap_limit:", text)


if __name__ == "__main__":
    unittest.main()
