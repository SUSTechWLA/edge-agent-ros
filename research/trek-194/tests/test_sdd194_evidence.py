"""SDD-194. Offline audit contracts, including truncated replies and compact planner input."""
from copy import deepcopy
import json
import unittest

from agent.initiative import Admission
from edge_contracts import initiative
from navigation.initiative import semantics
from tests.system import sdd194_evidence as evidence, sdd190_world as supply


class Input(unittest.TestCase):
    def test_compact_profile_only_changes_the_first_request(self):
        spec = supply.development()
        catalog = supply.World(spec).catalog()
        asks = []
        expected = ["inspect:工作站", "supply", "home"]

        def planner(role, facts, revision):
            asks.append((role, facts, revision))
            return {"goals": expected[:-1] if role == initiative.PLAN else expected}

        for small in (True, False):
            self.assertEqual(semantics.decompose(spec["text"], catalog, planner, True, compact=small), expected)
        self.assertEqual(asks[0][1], {"order": spec["text"], "categories": catalog["places"]})
        self.assertIn("allowed", asks[2][1])
        self.assertEqual(asks[1], asks[3])
        for role in (initiative.REVIEW, initiative.RESOLVE, initiative.RECHECK):
            self.assertEqual(semantics.roles(catalog, True, compact=True)[role], semantics.roles(catalog, True)[role])
        with self.assertRaises(ValueError):
            semantics.roles(catalog, False, compact=True)
        with self.assertRaises(ValueError):
            semantics.decompose(spec["text"], catalog, lambda *_: {"goals": ["map:工作站"]}, True, compact=True)

    def test_correction_requires_predecessor_and_same_frame(self):
        gate = Admission(None, None, None, type("Site", (), {"adaptive": True})(), "shift", "", adaptive=True)
        gate.valid = lambda *_: True
        gate.pin = lambda: "binding"
        for role, rev, op, previous in (
            (initiative.REVIEW, 1, None, {}), (initiative.REVIEW, 1, None, {initiative.PLAN: None}),
            (initiative.RECHECK, 2, "a", {initiative.RESOLVE: ("b", 2)}),
            (initiative.RECHECK, 2, "a", {initiative.RESOLVE: ("a", 1)}),
            (initiative.RECHECK, 2, "a", {initiative.RESOLVE: ("a", 2), initiative.RECHECK: None}),
            (initiative.RESOLVE, 2, "a", {initiative.RESOLVE: None}),
        ):
            with self.subTest(role=role, previous=previous), self.assertRaises(ValueError):
                gate.ask({"pin": "binding", "consulted": previous}, role, {}, rev, op)
        self.assertFalse(gate.calls)


class Evidence(unittest.TestCase):
    def setUp(self):
        self.rows = [next(row for row in evidence.sdd193_review.load()["llamacpp"]["rows"] if row["calls"])]
        self.call = self.rows[0]["calls"][0]
        self.call.update(route="local")
        self.meter = [dict(call_id=self.call["context"]["call_id"], input_sha256=self.call["input_sha256"],
                           model=evidence.LOCAL, ms=1, stop=True, provider="llamacpp",
                           usage=dict(prompt_tokens=self.call["usage"]["prompt_eval_count"],
                                      completion_tokens=self.call["usage"]["eval_count"]))]

    def test_meters_reject_identity_drift_duplicate_or_missing_calls(self):
        self.assertEqual(evidence.check_meter(self.rows, self.meter)["llamacpp"]["calls"], 1)
        for change in (dict(stop=False), dict(provider="deepseek"), dict(model="other"),
                       dict(input_sha256="0" * 64), dict(call_id="other"), dict(headers={})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                evidence.check_meter(self.rows, [dict(self.meter[0], **change)])
        with self.assertRaises(ValueError):
            evidence.check_meter(self.rows, [])
        with self.assertRaises(ValueError):
            evidence.check_meter(self.rows * 2, self.meter * 2)

    def test_incomplete_output_is_counted_without_becoming_an_accepted_proposal(self):
        self.meter[0]["stop"] = False
        self.call.update(status="rejected", proposal=None, error="model.adapter_failure")
        stats = evidence.check_meter(self.rows, self.meter)["llamacpp"]
        self.assertEqual((stats["rejected"], stats["incomplete"]), (1, 1))

    def test_no_private_fields_or_credentials_in_archive(self):
        for field in ("authorization", "reasoning_content", "api_key", "password", "thinking", "secret"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                evidence.read(json.dumps({field: "invalid"}).encode())
        with self.assertRaises(ValueError):
            evidence.read(json.dumps({"candidate": "sk-" + "a" * 24}).encode())
