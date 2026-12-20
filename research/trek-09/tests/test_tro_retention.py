"""SDD-169. Distinguish retrievability, feasibility and retained planning ability."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from tests.system.tro_retention.__main__ import load_records
from tests.system.tro_retention.experiment import compare, measure, run_layout, summarize, train
from tests.system.tro_retention.layout import DEV, QUERIES, TEST, challenge, connected, design, free_space, valid
from tests.system.tro_retention.lengths import describe

EVIDENCE = Path(__file__).resolve().parents[1]/"docs/evidence/tro-retention"


class Retention(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.item = run_layout(DEV[0])
        cls.data = cls.item["data"]
        cls.books, _ = train(cls.data)
        cls.table = {(r["query"], r["condition"], r["arm"]): r for r in cls.item["rows"]}

    def test_training_and_query_disjoint(self):
        self.assertFalse(set(DEV) & set(TEST))
        self.assertEqual(len(self.data["legs"]), 36)
        self.assertEqual(len(self.table), 99)
        self.assertEqual(list(self.table), design(DEV[0]))
        self.assertTrue(all(leg[0][0] < leg[-1][0] for leg in self.data["legs"].values()))
        self.assertTrue(all(a >= b+2 for a, b in QUERIES.values()))
        self.assertEqual(len(self.item["writes"]), 3*36)
        self.assertTrue(all(w["accepted"] and w["unchanged"] and not w["repeated"]
                            for w in self.item["writes"]))

    def test_clearance_counts_corner_contacts_and_large_steps(self):
        a, b = [.875, .875], [1.125, 1.125]
        free = {(1, 1), (1, 2), (2, 2)}
        self.assertTrue(connected(free, a, b))
        self.assertFalse(valid(free, [a, b], a, b))
        free.add((2, 1))
        self.assertTrue(valid(free, [a, b], a, b))
        self.assertFalse(valid(free, [a, b], b, a))
        self.assertFalse(valid(free, [[.55, .55], b], [.55, .55], b))

    def test_pressure_and_restoration_are_distinct(self):
        old = self.table["old", "open", "prior"]
        restored = self.table["old", "open", "restored"]
        self.assertEqual(restored["path"], old["path"])
        self.assertEqual(restored["available"], old["available"])
        for q in QUERIES:
            self.assertTrue(self.table[q, "open", "p28"]["hit"])
            fallback = self.table[q, "open", "p32"]
            self.assertEqual((fallback["calls"], fallback["hit"], fallback["valid"]), (1, False, True))
            blocked = self.table[q, "open", "p32_no"]
            self.assertEqual((blocked["calls"], blocked["hit"], blocked["missed"]), (0, False, True))
        report = summarize([self.item])
        self.assertEqual(report["paired"]["new"]["new_valid"], 0)
        self.assertEqual(report["paired"]["new"]["new_hit"], 1)

    def test_rejects_stale_or_blocked_reuse(self):
        cached = self.table["old", "open", "updated"]
        for condition in ("closed", "unknown", "detour", "epoch", "corrupt"):
            r = self.table["old", condition, "updated"]
            self.assertFalse(r["hit"])
            self.assertEqual(r["calls"], 1)
            self.assertEqual(r["correct_denial"], condition in ("closed", "unknown"))
            self.assertEqual(r["valid"], condition in ("detour", "epoch", "corrupt"))
            forged = dict(r, calls=0, path=cached["path"], linked=cached["linked"], reason=None)
            free = free_space(challenge(self.data, "old", condition))
            measured = measure(self.data, self.books, forged, free, r["reachable"])
            self.assertTrue(measured["invalid_reuse"])
            self.assertFalse(measured["valid"])

    def test_wrong_source_plan_and_call_count(self):
        row = self.table["mixed", "open", "updated"]
        free = free_space(self.data["grid"])
        scored = measure(self.data, self.books, dict(row, linked=["other-0"]), free, True)
        self.assertTrue(scored["invalid_reuse"])
        with self.assertRaisesRegex(ValueError, "calls"):
            measure(self.data, self.books, dict(row, calls=1), free, True)
        changed = deepcopy(self.item)
        changed["rows"].pop()
        with self.assertRaisesRegex(ValueError, "coverage"):
            compare(changed, self.item)
        for k, value in (("calls", 42), ("linked", ["wrong"]), ("path", [[0., 0.]])):
            changed = deepcopy(self.item)
            changed["rows"][0][k] = value
            with self.assertRaisesRegex(ValueError, "replay_rows"):
                compare(changed, self.item)

    def test_saved_counts_and_paired_lengths(self):
        report, records = load_records(EVIDENCE)
        self.assertEqual(report["sha256"], "9f05987cb1ff6a75f8f86a686205408d3034ff735387708019ca42aea0c4ee2b")
        self.assertEqual(summarize(records), report["summary"])
        self.assertEqual(report["summary"]["cells"], 3168)
        for record in records:
            self.assertEqual([(r["query"], r["condition"], r["arm"]) for r in record["rows"]],
                             design(record["data"]["seed"]))
        self.assertEqual(describe(records), dict(maps=32, longer_maps=29, longer_queries=83,
                                                percent=3.4451, paired_map_bootstrap_95=[1.5315, 5.0002]))

    def test_rejects_different_split_version_and_digest(self):
        report, _ = load_records(EVIDENCE)
        with self.assertRaisesRegex(ValueError, "split"):
            load_records(EVIDENCE, dev=True)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/"records.json.gz").write_bytes(b"bad")
            (root/"report.json").write_text(json.dumps(report), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "digest"):
                load_records(root)
            report["version"] = "0.0.0"
            (root/"report.json").write_text(json.dumps(report), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "version"):
                load_records(root)


if __name__ == "__main__":
    unittest.main()
