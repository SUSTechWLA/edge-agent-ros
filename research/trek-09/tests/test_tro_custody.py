"""SDD-170 AC-1 through AC-4. Run without the optional MuJoCo dependencies."""
import gzip
import json
import unittest

from tests.system.tro_custody import audit, run


class CustodyTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(gzip.decompress(audit.SOURCE.read_bytes()))
        self.row = self.doc["trials"][12]

    def test_paired_design_and_frozen_scores(self):
        self.assertEqual(self.doc["sources"], run.version())
        self.assertEqual([row["scene"] for row in self.doc["trials"]], list(run.design()))
        report = audit.summary()
        self.assertEqual(report, json.loads(audit.SUMMARY.read_bytes()))
        self.assertEqual([report["counts"][name]["success"] for name in audit.METHODS], [16, 16, 8, 8])
        self.assertEqual(report["counts"]["fixed"]["incorrect_completion"], 8)
        self.assertEqual(report["counts"]["cursor"]["placed"], 16)
        self.assertEqual(report["faults"], {
            "wrong_id": "unattributed", "missing": "unattributed", "wrong_tray": "container_conflict"})

    def test_missing_lift_contact(self):
        self.row["actions"][2]["frames"][-1]["contacts"] = ["moving"]
        with self.assertRaisesRegex(ValueError, "lift|grip"):
            audit.verify(self.row)

    def test_no_container_support(self):
        self.row["actions"][-1]["frames"][-1]["contacts"] = []
        self.assertFalse(audit.verify(self.row)["success"])

    def test_query_binding(self):
        self.row["queries"][0]["operation_id"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "operation query"):
            audit.verify(self.row)

    def test_old_checkpoint(self):
        self.row["at_crash"]["held"] = False
        with self.assertRaisesRegex(ValueError, "crash state"):
            audit.verify(self.row)

    def test_missing_termination(self):
        self.row["processes"][0]["exit_code"] = 0
        with self.assertRaisesRegex(ValueError, "process"):
            audit.verify(self.row)

    def test_duplicate_release(self):
        self.row["actions"].insert(6, self.row["actions"][5])
        with self.assertRaisesRegex(ValueError, "actions"):
            audit.verify(self.row)

    def test_missing_parent_event(self):
        self.row["events"][-1]["parent_event_id"] = None
        with self.assertRaisesRegex(ValueError, "event order"):
            audit.verify(self.row)


if __name__ == "__main__":
    unittest.main()
