"""SDD-168 AC-1, AC-4 and AC-5. Offline recount, paired receipts and omissions."""
from __future__ import annotations

import csv
import json
import unittest
from zipfile import ZipFile

from tests.system.tro_challenge import __main__ as review


class IndependentReview(unittest.TestCase):
    def setUp(self):
        with ZipFile(review.ARCHIVE) as file:
            self.dev = json.loads(file.read("development-recount.json"))
            self.inner = json.loads(file.read("first-challenge.json"))
            self.public = json.loads(file.read("public-challenge.json"))
        with (review.HERE.parent / "tro_mission/plan.csv").open(encoding="utf-8-sig") as file:
            self.plan = list(csv.DictReader(file))
        self.ids = {line["trial_id"] for line in self.plan if line["method"] == "trek"}

    def test_source_identities_summary_and_pairing(self):
        summary = review.summarize()
        self.assertEqual(summary, json.loads(review.SUMMARY.read_bytes()))
        for split, n in (("development", 36), ("generated", 576)):
            panel = summary[split]
            self.assertEqual(panel["audited"], 4 * n)
            self.assertEqual(panel["blocks"], n)
            self.assertEqual(panel["paired_outcomes"]["history_replan_success"], {"11": n})
            self.assertEqual(panel["paired_outcomes"]["queue_only_success"]["10"], n // 3)
            self.assertEqual(panel["paired_outcomes"]["cursor_only_success"]["10"], n // 2)
        self.assertEqual(summary["challenge"]["transitions"], {
            "pass/exception": 72, "exception/exception": 68, "reject/reject": 1424})

    def test_replacing_an_observation_cannot_preserve_a_complete_panel(self):
        self.dev["rows"]["absent"] = self.dev["rows"].pop("T07-001")
        with self.assertRaisesRegex(ValueError, "trial T07-001"):
            review.panel(self.dev, self.plan, False)

    def test_changed_command_count_invalidates_published_totals(self):
        self.dev["rows"]["T07-001"]["commands"] += 1
        with self.assertRaisesRegex(ValueError, "totals"):
            review.panel(self.dev, self.plan, False)

    def test_swapped_public_controls_do_not_match(self):
        cases = self.public["cases"]
        cases[1], cases[2] = cases[2], cases[1]
        with self.assertRaisesRegex(ValueError, "different controls"):
            review.controls(self.inner, self.public, self.ids)

    def test_exception_is_not_a_rejection(self):
        case = next(row for row in self.public["cases"] if row[3] == "exception")
        case[3] = "reject"
        with self.assertRaisesRegex(ValueError, "case aggregates"):
            review.controls(self.inner, self.public, self.ids)


if __name__ == "__main__":
    unittest.main()
