"""SDD-171. Re-audit all recorded adapters without a third-party install."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from tests.system.tro_matched.review import inspect, load, review

EVIDENCE = Path(__file__).resolve().parents[1]/"docs/evidence/tro-matched"
ARCHIVE = EVIDENCE/"records-001.zip"


class MatchedOrders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, cls.records = load(ARCHIVE)
        cls.report = review(ARCHIVE)

    def example(self, method, case):
        for spec, row in zip(self.manifest["design"], self.records):
            if spec["case"] == case and spec["method"] == method:
                return spec, deepcopy(row)
        self.fail("missing order")

    def test_every_record_and_matched_pair(self):
        self.assertEqual(sha256(ARCHIVE.read_bytes()).hexdigest(),
                         "9a4b777758af8502e60874d927f1bab0a0e87367068b1597585134c9792660c4")
        self.assertEqual(self.report, json.loads((EVIDENCE/"report-001.json").read_bytes()))
        self.assertEqual(len(self.records), 144)
        self.assertEqual(sum(r["restart"] for r in self.report["rows"]), 108)
        self.assertEqual(sum(r["effects"] for r in self.report["rows"]), 1038)
        for key, method in self.report["summary"].items():
            count = 24 if key == "ura" else 42
            self.assertEqual(method["total"]["success"], count)
            self.assertEqual(method["paired"]["same_trajectory"], count)
            self.assertEqual(method["total"]["duplicate_effects"]+method["total"]["stale_effects"], 0)

    def test_native_and_station_verdict_differ(self):
        for case in ("lost", "both", "index", "stable"):
            _, row = self.example("phy", case)
            self.assertEqual(row["native"]["task"], "failed")
            self.assertEqual(row["native"]["statuses"][0], "unknown")
            self.assertTrue(row["audit"]["success"])
        spec, row = self.example("phy", "saved")
        self.assertEqual(row["native"]["task"], "succeeded")
        row["native"]["task"] = "failed"
        with self.assertRaisesRegex(ValueError, "native verdict"):
            inspect(row, spec)

    def test_recovery_controls_and_unknown_halt(self):
        for m in self.report["summary"].values():
            for k in ("index", "stable"):
                self.assertEqual(m["cases"][k]["success"], 6)
            self.assertEqual(m["cases"]["offline"]["success"], 0)
            self.assertEqual(m["cases"]["offline"]["effects"], 6)
        spec, row = self.example("ura", "index")
        row["index"]["ticket"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "index"):
            inspect(row, spec)
        spec, row = self.example("ura", "offline")
        row["halt"] = ""
        with self.assertRaisesRegex(ValueError, "termination"):
            inspect(row, spec)

    def test_reject_wrong_process_and_ticket(self):
        spec, row = self.example("phy", "both")
        row["exits"] = [0]
        with self.assertRaisesRegex(ValueError, "process"):
            inspect(row, spec)
        spec, row = self.example("trek", "both")
        next(e for e in row["events"] if e["kind"] == "lookup")["ticket"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "event sequence"):
            inspect(row, spec)
        spec, row = self.example("trek", "both")
        row["checkpoint"]["state"]["revision"] = 0
        with self.assertRaisesRegex(ValueError, "logical checkpoint"):
            inspect(row, spec)

    def test_reject_duplicate_receipt_invalid_report_or_unsafe_recovery(self):
        spec, row = self.example("phy", "saved")
        row["report"]["items"] = {}
        with self.assertRaisesRegex(ValueError, "audit mismatch"):
            inspect(row, spec)
        spec, row = self.example("ura", "edit")
        row["receipts"].append(row["receipts"][-1])
        with self.assertRaisesRegex(ValueError, "effect count"):
            inspect(row, spec)
        spec, row = self.example("trek", "offline")
        row["events"].append(row["events"][1])
        with self.assertRaisesRegex(ValueError, "effect count"):
            inspect(row, spec)

    def test_inventory_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp)/"changed.zip"
            with ZipFile(ARCHIVE) as src, ZipFile(bad, "w") as dest:
                for name in src.namelist():
                    dest.writestr(name, b"{}" if name == "manifest.json" else src.read(name))
            with self.assertRaisesRegex(ValueError, "digest"):
                load(bad)
            with ZipFile(bad, "w") as dest:
                dest.writestr("hashes.json", b"{}")
            with self.assertRaisesRegex(ValueError, "inventory"):
                load(bad)


if __name__ == "__main__":
    unittest.main()
