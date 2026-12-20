"""SDD-175. Offline replay, permissions, model receipts and station accounting."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from tests.system.tro_native.driver import local_only, usable
from tests.system.tro_native.review import ALL, files, inspect, review
from tests.system.tro_native.site import design

ROOT = Path(__file__).resolve().parents[1]/"docs/evidence/tro-native"


class NativeComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hashes, cls.probe, cls.records = files(ROOT)
        cls.report = review(ROOT)

    def test_sources_and_complete_crossover(self):
        self.assertEqual(self.hashes, {"records.json.gz": "7f229f117be9b005dc41779970ae6d93c84b7cbb10e402c132cf7cd1092c7a0d",
                                       "bound.json.gz": "b38a782e551599419edb57e8636494438f8aa5dc20281f8fb10a17a5310bf945",
                                       "family.json.gz": "4ebadea3dffdc051a4a191f47c581508f1808d8f588d22a46ffec60e4868859b"})
        self.assertEqual(self.report, json.loads((ROOT/"report.json").read_bytes()))
        self.assertEqual(len(self.records), 60)
        self.assertEqual(self.report["probe"]["effects"], 1)
        self.assertEqual(self.probe["stages"][0]["arguments"], {"action": "move", "target": "1"})

    def test_native_verdict_not_whole_order(self):
        primary = self.report["summary"]["phy"]
        self.assertEqual((primary["native"]["succeeded"], primary["duties"], primary["success"]), (4, 0, 0))
        self.assertEqual(primary["edits"], 2)
        self.assertEqual(self.report["summary"]["phy_reminded"]["calls"], 42)
        self.assertEqual(self.report["summary"]["phy_workflow"]["malformed"], 12)
        for key in ("trek", "phy_bound"):
            result = self.report["summary"][key]
            self.assertEqual((result["identical"], result["attempts"], result["effects"]), (12, 194, 182))

    def test_wrong_model_truncation_and_permission(self):
        valid = self.probe["calls"][0]
        self.assertTrue(usable(valid))
        for invalid in (dict(valid, finish="length"), dict(valid, model="unrelated"), {"finish": "error"}):
            self.assertFalse(usable(invalid))
        row = deepcopy(self.records[0])
        row["calls"][0]["tools"][0]["name"] = "exec"
        with self.assertRaisesRegex(ValueError, "permission"):
            inspect(row, design()[0], "phy")
        for event, args in (("socket.connect", (None, ("192.0.2.10", 80))),
                            ("socket.getaddrinfo", ("external.invalid",))):
            with self.assertRaises(PermissionError):
                local_only(event, args)

    def test_forged_workflow_actions_and_reports(self):
        for key, value in (("edits", []), ("report", None), ("receipts", [])):
            row = deepcopy(self.records[-1])
            row[key] = value
            with self.assertRaisesRegex(ValueError, "station trace"):
                inspect(row, design()[-1], ALL[-1])
        row = deepcopy(self.records[-1])
        row["stages"][0]["handle"] = "wrong"
        with self.assertRaisesRegex(ValueError, "stage"):
            inspect(row, design()[-1], ALL[-1])

    def test_invalid_native_result_cannot_pass(self):
        row = deepcopy(self.records[-1])
        row["calls"][0]["model"] = "unverified"
        with self.assertRaisesRegex(ValueError, "invalid response"):
            inspect(row, design()[-1], ALL[-1])
        row = deepcopy(self.records[-1])
        row["proposals"] = []
        with self.assertRaisesRegex(ValueError, "proposals"):
            inspect(row, design()[-1], ALL[-1])


if __name__ == "__main__":
    unittest.main()
