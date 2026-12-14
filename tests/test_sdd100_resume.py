"""SDD-100 AC-7, AC-9. Only verified stages advance. No hardware or model."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import skill_workflows
from edge_contracts import skill_workflow as contract


def workflow():
    return contract.validate_skill({
        "schema_version": 2, "id": "inspection", "version": "1", "name": "inspection",
        "description": "Inspect and select a bay.", "workflow_kind": "staged_workflow",
        "atomic_tools": ["scan", "inspect", "refresh"],
        "stages": [
            {"stage_id": "scan", "primitive": "scan"},
            {"stage_id": "inspect", "primitive": "inspect", "effect": "actuation",
             "suspend_for_decision": {"trigger": [{"metric": "ambiguous", "op": "truthy"}],
                                      "decision_field": "bay", "allowed_options": ["A", "B"]},
             "verifier": {"predicates": [{"metric": "metrics.confirmed", "op": "truthy"}]},
             "local_recovery": {"tool": "refresh", "max_retries": 1}},
        ],
    })


def policy(core):
    return {"schema": contract.SITE_POLICY_SCHEMA, "site_id": "west",
            "core_library_digest": contract.core_library_digest(core)}


def execute(skill, invoke, **kwargs):
    return contract.execute_staged_skill(
        skill, invoke_primitive=invoke, read_context=lambda *_: {"ambiguous": True},
        **kwargs,
    )


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.skill = workflow()
        self.ok = {"ok": True, "metrics": {"confirmed": True}}
        self.invoke = Mock(return_value=self.ok)
        out = execute(self.skill, self.invoke)
        self.assertEqual(out["verdict"], "suspended")
        self.assertEqual(self.invoke.call_count, 1)
        self.checkpoint = json.loads(json.dumps(out["checkpoint"]))
        self.invoke.reset_mock()

    def test_resume_continues_once_with_original_operation(self):
        decide = Mock(return_value="B")
        out = execute(self.skill, self.invoke, initial_checkpoint=self.checkpoint, decision_callback=decide)
        self.assertEqual((out["verdict"], out["llm_calls"]), ("ok", 1))
        decide.assert_called_once()
        self.invoke.assert_called_once_with("inspect", {"bay": "B"}, {
            "operation_id": "op-0", "stage_index": 1, "stage_id": "inspect", "attempt": 0,
        })

    def test_bad_resume_refuses_before_observation_decision_or_tool(self):
        bad = [{}, [], {**self.checkpoint, "stage_index": 0, "stage_id": "scan"}]
        for name, values in {
            "stage_index": [-1, 0, 2, True, "1"], "stage_id": ["other"],
            "skill_digest": ["stale"], "skill_id": ["other"], "skill_version": ["2"],
            "operation_id": ["other"], "map_revision": ["old"], "decision_field": ["other"],
            "allowed_options": [["A", "C"]], "stage_decisions": [{"bay": "C"}, {"unlisted": 42}],
            "llm_calls": [-1, False], "recovery_attempts": ["x", 2], "motion_started": ["false"],
        }.items():
            bad.extend({**self.checkpoint, name: value} for value in values)
        for cp in bad:
            with self.subTest(checkpoint=cp):
                observe, decide = Mock(return_value={}), Mock(return_value="A")
                out = contract.execute_staged_skill(
                    self.skill, initial_checkpoint=cp, read_context=observe,
                    decision_callback=decide, invoke_primitive=self.invoke,
                )
                self.assertEqual(out["verdict"], "refused")
                observe.assert_not_called()
                decide.assert_not_called()
                self.invoke.assert_not_called()

    def test_site_change_invalidates_resume_even_when_skill_digest_is_same(self):
        core = [self.skill]
        first, _ = contract.apply_site_policy_overlay(core, policy(core))
        changed, _ = contract.apply_site_policy_overlay(core, {**policy(core), "version": "2"})
        saved = execute(first[0], self.invoke)["checkpoint"]
        self.invoke.reset_mock()
        for skill, cp in [(self.skill, saved), (changed[0], saved), (first[0], self.checkpoint)]:
            out = execute(skill, self.invoke, initial_checkpoint=cp, decision_callback=lambda *_: "A")
            self.assertEqual(out["verdict"], "refused")
        self.invoke.assert_not_called()

    def test_plain_stage_requires_confirmed_receipt(self):
        for receipt in (None, {}, [], {"ok": "false"}, {"ok": 1}, {"ok": True, "operation_id": "other"}):
            with self.subTest(receipt=receipt):
                invoke = Mock(return_value=receipt)
                out = execute(self.skill, invoke)
                self.assertEqual((out["verdict"], out["stage_index"]), ("failed", 0))
                invoke.assert_called_once()

    def test_uncertain_result_never_blindly_replays(self):
        for receipt in (TimeoutError(), None, {}, {"ok": True}, {**self.ok, "ok": False},
                        {**self.ok, "status": "UNKNOWN"}, {**self.ok, "stage_id": "scan"},
                        {**self.ok, "verified": False}, {**self.ok, "metrics": {"confirmed": None}},
                        {**self.ok, "metrics": {"confirmed": "false"}},
                        {**self.ok, "metrics": {"confirmed": float("nan")}}):
            with self.subTest(receipt=receipt):
                invoke = Mock(side_effect=[receipt, self.ok, self.ok])
                out = execute(self.skill, invoke, initial_checkpoint=self.checkpoint,
                              decision_callback=lambda *_: "B")
                self.assertEqual((out["verdict"], out["recovery_attempts"]), ("failed", 0))
                self.assertTrue(out["motion_started"])
                invoke.assert_called_once()

    def test_recovery_requires_its_own_result_before_replaying(self):
        negative = {"ok": True, "metrics": {"confirmed": False}}
        for receipt in (None, {"ok": False}, TimeoutError()):
            with self.subTest(receipt=receipt):
                invoke = Mock(side_effect=[negative, receipt, self.ok])
                out = execute(self.skill, invoke, initial_checkpoint=self.checkpoint,
                              decision_callback=lambda *_: "A")
                self.assertEqual((out["verdict"], out["recovery_attempts"]), ("failed", 1))
                self.assertEqual([call.args[0] for call in invoke.call_args_list], ["inspect", "refresh"])


class PolicyTests(unittest.TestCase):
    def test_binding_is_mandatory(self):
        core = [workflow()]
        for digest in (None, "", False, 1, "0" * 64):
            with self.subTest(digest=digest), self.assertRaises(contract.SitePolicyViolation):
                contract.apply_site_policy_overlay(core, {**policy(core), "core_library_digest": digest})
        original = policy(core)
        core[0]["stages"][0]["args"]["bay"] = "changed_after_validation"
        with self.assertRaises(contract.SitePolicyViolation):
            contract.apply_site_policy_overlay(core, original)

    def test_enabled_policy_is_checked_on_every_read_including_cache_hits(self):
        directory = ROOT / "plugins/skills"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            os.environ.pop("EDGE_SITE_POLICY_PATH", None)
            core, errors = skill_workflows.load_skills(directory=directory)
            self.assertTrue(core)
            self.assertEqual(errors, [])
            path = Path(tmp) / "site.json"
            os.environ["EDGE_SITE_POLICY_PATH"] = str(path)
            valid = {**policy(core), "enabled_skills": []}
            path.write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual(skill_workflows.load_skills(directory=directory), ([], []))
            for bad in (None, b"{", b"null", b"\xff", b'{"schema":"edge.site_policy.v1","site_id":"west"}'):
                if bad is None:
                    path.unlink()
                else:
                    path.write_bytes(bad)
                with self.subTest(bad=bad), self.assertRaises(contract.SitePolicyViolation):
                    skill_workflows.load_skills(directory=directory)
            del os.environ["EDGE_SITE_POLICY_PATH"]
            self.assertEqual(skill_workflows.load_skills(directory=directory), (core, []))


if __name__ == "__main__":
    unittest.main()
