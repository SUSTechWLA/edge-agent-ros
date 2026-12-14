"""SDD-100 AC-8. Reject missing evidence and preserve the active skill on failure."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skill_consolidator import (
    ConsolidationError, evaluate_consolidation_gate, extract_recurring_patterns,
    publish_approved_skill, rollback_published_skill, synthesize_staged_skill_candidate,
)


def trace(task):
    return {"task_id": task, "status": "SUCCEEDED", "witness_verified": True, "llm_calls": 2,
            "steps": [{"tool": "lookup", "effect": "read", "args": {"office": {"code": "GATE-E"}}},
                      {"tool": "query", "effect": "read"}]}


def report(calls):
    return {"overall_pass_rate": 1.0, "mean_llm_calls": calls, "total": 1, "passed": 1,
            "by_category": {"known": {"pass_rate": 1.0, "total": 1, "passed": 1}},
            "rows": [{"id": "case", "category": "known", "passed": True}]}


class PublicationTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.target = Path(td.name) / "active"
        self.backup = Path(td.name) / "backup"
        self.active = self.target / "query-office.skill.json"
        self.pattern, = extract_recurring_patterns([trace("a"), trace("b")])
        self.candidate = self.skill("1.0.0")

    def skill(self, version):
        return synthesize_staged_skill_candidate(self.pattern, skill_id="query_office", version=version)

    def test_independent_complete_traces_only(self):
        self.assertEqual(self.pattern["steps"][0]["args"], {"office": "$arg.office"})
        invalid = [trace("a"), trace(" a "), trace(""), {**trace("b"), "witness_verified": 1},
                   {**trace("b"), "llm_calls": True}, {**trace("b"), "llm_calls": "unknown"}]
        for step in (None, {}, {"tool": "move"}, {"tool": "move", "effect": "invalid"},
                     {"tool": "move", "effect": "actuation", "args": []}):
            item = trace("b")
            item["steps"].insert(1, step)
            invalid.append(item)
        for bad in invalid:
            with self.subTest(item=bad):
                self.assertEqual(extract_recurring_patterns([trace("a"), bad]), [])
        self.assertEqual(extract_recurring_patterns([{**trace(t), "trace_id": "one"} for t in ("a", "b")]), [])
        self.pattern["source_trace_digests"] *= 2
        with self.assertRaises(ConsolidationError):
            self.skill("2.0.0")

    def test_invalid_reports_do_not_advance(self):
        for patch in ({"by_category": {}}, {"by_category": {"new": {"pass_rate": 1}}},
                      {"overall_pass_rate": float("nan")}, {"overall_pass_rate": 1.2},
                      {"mean_llm_calls": -1}, {"mean_llm_calls": False},
                      {"mean_context_bytes": float("inf")}, {"total": 0}, {"rows": []},
                      {"rows": [{"id": "another", "category": "known", "passed": True}]},
                      {"by_category": {"known": {"pass_rate": float("nan")}}}):
            with self.subTest(patch=patch):
                for base, cand in ((report(2), {**report(0), **patch}), ({**report(2), **patch}, report(0))):
                    self.assertFalse(evaluate_consolidation_gate(base, cand, self.candidate)["admitted"])
        for patch in ({"skill_digest": "unrelated"}, {"skill_id": "other"}, {"mean_llm_calls": 2}):
            self.assertFalse(evaluate_consolidation_gate(
                report(2), {**report(0), **patch}, self.candidate)["admitted"])
        # Legacy aggregates still require the same categories even if a missing category scored zero.
        weak = {"by_category": {"known": {"pass_rate": 1}, "edge": {"pass_rate": 0}},
                "overall_pass_rate": 0.5, "mean_llm_calls": 2}
        self.assertFalse(evaluate_consolidation_gate(weak, report(0), self.candidate)["admitted"])

    def publish(self, skill):
        receipt = evaluate_consolidation_gate(report(2), report(0), skill)
        self.assertTrue(receipt["admitted"], receipt)
        return publish_approved_skill(skill, gate_receipt=receipt, approval_digest=skill["digest"],
                                      target_dir=self.target, backup_dir=self.backup)

    def rollback(self):
        return rollback_published_skill("query_office", target_dir=self.target, backup_dir=self.backup)

    def test_publisher_revalidates_the_snapshot(self):
        self.publish(self.candidate)
        original = self.active.read_bytes()
        proposed = self.skill("2.0.0")
        gate = evaluate_consolidation_gate(report(2), report(0), proposed)
        forged = deepcopy(proposed)
        forged["stages"][0]["args"]["office"] = "different"
        for candidate, receipt in ((forged, gate), ({**proposed, "watchdog_s": 0}, gate),
                                   (proposed, {**gate, "admitted": "false"}),
                                   (proposed, {**gate, "candidate_id": "other"})):
            with self.assertRaises(ConsolidationError):
                publish_approved_skill(candidate, gate_receipt=receipt, approval_digest=proposed["digest"],
                                       target_dir=self.target, backup_dir=self.backup)
            self.assertEqual(self.active.read_bytes(), original)

    def test_rollback_checks_backup_before_replacing_and_republish_is_idempotent(self):
        self.publish(self.candidate)
        original = self.active.read_bytes()
        backup = self.backup / self.active.name
        self.publish(self.skill("2.0.0"))
        self.assertTrue(self.publish(self.skill("2.0.0"))["unchanged"])
        self.assertEqual(backup.read_bytes(), original)
        current = self.active.read_bytes()
        backup.unlink()
        with self.assertRaises(ConsolidationError):
            self.rollback()
        self.assertEqual(self.active.read_bytes(), current)
        for invalid in (b"{", current, json.dumps({**json.loads(original), "id": "other"}).encode()):
            backup.write_bytes(invalid)
            with self.assertRaises(ConsolidationError):
                self.rollback()
            self.assertEqual(self.active.read_bytes(), current)
        backup.write_bytes(original)
        self.assertEqual(self.rollback()["action"], "restored_backup")
        self.assertEqual(self.active.read_bytes(), original)

    def test_stale_rollback_never_removes_an_unrelated_or_changed_skill(self):
        self.publish(self.candidate)
        with self.assertRaises(ConsolidationError):
            rollback_published_skill("query-office", target_dir=self.target, backup_dir=self.backup)
        changed = json.dumps({**json.loads(self.active.read_bytes()), "version": "9"}).encode()
        self.active.write_bytes(changed)
        with self.assertRaises(ConsolidationError):
            self.rollback()
        self.assertEqual(self.active.read_bytes(), changed)


if __name__ == "__main__":
    unittest.main()
