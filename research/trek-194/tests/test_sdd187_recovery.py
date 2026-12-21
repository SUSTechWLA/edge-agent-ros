"""SDD-187 AC-4. Durable decisions and station replay, with no model or formal trial data."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from navigation.initiative import policy, session
from navigation.open_floor.journal import Journal
from tests.system.sdd190_world import World, development


class Exercise(World):
    """Inject failures on the reply channel only. The original effect stays at the station."""

    def __init__(self):
        super().__init__(development())
        self.sent = []
        self.lookups = []
        self.failure = None
        self.unavailable = set()
        self.alter_view = None

    def query(self, op):
        self.lookups.append(op)
        if op in self.unavailable:
            return None
        return super().query(op)

    def execute(self, command):
        self.sent.append(deepcopy(command))
        receipt = super().execute(command)
        if self.failure and command["kind"] == self.failure[0]:
            _, fault = self.failure
            self.failure = None
            return fault(receipt)
        return receipt

    def view(self):
        result = super().view()
        if self.alter_view:
            self.alter_view(result)
        return result


class Recovery(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.db = Path(work.name) / "station.db"
        self.key = "exercise-delivery"
        self.identity = dict(trace=dict(trace_id="test-trace"), operation_id="exercise/step/1")
        self.site = Exercise()
        self.assignment = dict(order=development()["text"], catalog=self.site.catalog(),
                               goals=["inspect:工作站", "supply", "home"])
        self.calls = []

    def choose(self, role, facts, revision):
        self.calls.append((role, revision))
        return dict(findings=[dict(evidence=v, item="记号笔" if "记号笔" in v else "无需")
                              for v in facts["observations"]])

    def perform(self, active=lambda: True, ask=None):
        return session.run(self.db, self.key, self.identity, self.assignment,
                           self.site, ask or self.choose, active)

    def saved(self):
        with Journal(self.db) as journal:
            return journal.load(self.key)

    def check_completed_once(self, result):
        self.assertEqual(result["effects"], self.site.receipts)
        self.assertTrue(self.site.audit()["success"])
        self.assertEqual(len(self.calls), 1)
        commands = self.site.sent
        self.assertEqual(len(commands), len({c["operation_id"] for c in commands}))
        self.assertEqual(sum(c["kind"] == "pick" for c in commands), 1)
        self.assertEqual(sum(c["kind"] == "place" for c in commands), 1)
        self.assertEqual(len(commands), len(self.site.receipts))
        self.assertEqual(self.site.audit()["replayed"], 0)
        before = deepcopy(commands)
        self.assertEqual(self.perform(), result)
        self.assertEqual(self.site.sent, before)
        self.assertEqual(len(self.calls), 1)

    def test_unknown_pick_survives_reopen_and_only_queries_the_same_operation(self):
        self.site.failure = ("pick", lambda receipt: None)
        self.assertIsNone(self.perform())
        pending = self.saved()["pending"]
        self.assertEqual(pending, self.site.sent[-1])
        self.assertEqual(pending["kind"], "pick")
        op = pending["operation_id"]
        self.site.unavailable.add(op)
        before = deepcopy(self.site.sent)
        for _ in range(2):
            self.assertIsNone(self.perform())
            self.assertEqual(self.site.lookups[-1], op)
            self.assertEqual(self.site.sent, before)
        self.site.unavailable.clear()
        self.check_completed_once(self.perform())

    def test_wrong_operation_on_committed_placement_never_reissues(self):
        def altered(receipt):
            receipt["command"]["operation_id"] = "other-request"
            return receipt

        self.site.failure = ("place", altered)
        self.assertIsNone(self.perform())
        pending = self.saved()["pending"]
        self.assertEqual(pending["kind"], "place")
        self.assertEqual(self.site.audit()["places"], 1)
        self.check_completed_once(self.perform())
        self.assertIn(pending["operation_id"], self.site.lookups)

    def test_timeout_after_charge_requires_original_station_record(self):
        def timeout(receipt):
            raise TimeoutError("response missing after charge")

        self.site.failure = ("charge", timeout)
        with self.assertRaises(TimeoutError):
            self.perform()
        op = self.saved()["pending"]["operation_id"]
        self.check_completed_once(self.perform())
        self.assertIn(op, self.site.lookups)

    def test_authority_loss_reconciles_effect_without_further_dispatch(self):
        self.site.failure = ("pick", lambda receipt: None)
        self.assertIsNone(self.perform())
        before = deepcopy(self.site.sent)
        with self.assertRaisesRegex(ValueError, "station_unavailable"):
            self.perform(active=lambda: False)
        self.assertEqual(before, self.site.sent)
        self.assertIn(before[-1]["operation_id"], self.site.lookups)
        self.assertEqual(self.saved()["held"], before[-1]["target"])
        self.assertEqual(self.site.audit()["places"], 0)

    def test_withdrawn_between_decision_and_dispatch(self):
        flags = iter((True, False))
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            self.perform(active=lambda: next(flags))
        self.assertEqual(self.site.sent, [])
        self.assertEqual(self.site.receipts, [])

    def test_inflight_identity_and_assignment_cannot_change(self):
        self.site.failure = ("move", lambda receipt: None)
        self.assertIsNone(self.perform())
        before = deepcopy(self.site.sent)
        self.identity["trace"]["trace_id"] = "other-trace"
        with self.assertRaisesRegex(ValueError, "journal_trace_conflict"):
            self.perform()
        self.identity["trace"]["trace_id"] = "test-trace"
        self.assignment["order"] += "另加一次检查"
        with self.assertRaisesRegex(ValueError, "journal_request_conflict"):
            self.perform()
        self.assertEqual(self.site.sent, before)
        self.assertEqual(self.calls, [])

    def test_map_clock_position_or_charge_change_after_move_blocks_next_effect(self):
        mutations = [("site", "foreign", "stale_observation"), ("frame", True, "stale_observation"),
                     ("here", "0", "stale_observation"), ("energy", 2, "changed_budget"),
                     ("edges", {}, "map_changed")]
        for key, value, reason in mutations:
            with self.subTest(key=key):
                self.key = "map-" + key
                self.site = Exercise()

                def change(view):
                    if view["frame"] == 1:
                        view[key] = value

                self.site.alter_view = change
                with self.assertRaisesRegex(ValueError, reason):
                    self.perform()
                self.assertEqual(len(self.site.sent), 1)
                self.assertEqual(self.saved()["effects"], self.site.receipts)

    def test_insufficient_round_trip_and_charge_before_first_step(self):
        view = self.site.view()
        initial = policy.initial(self.assignment["order"], self.assignment["goals"],
                                 self.assignment["catalog"], view["site"])
        remaining = view["reserve"] + 1
        with self.assertRaisesRegex(ValueError, "capacity"):
            policy.decide(deepcopy(initial), dict(view, energy=remaining, capacity=remaining))
        self.assertEqual(policy.decide(deepcopy(initial), dict(view, energy=view["reserve"])), ("charge", "0"))
        self.assertEqual(self.site.sent, [])

    def test_invalid_station_reply_rolls_back_before_original_reconciliation(self):
        for key, value in (("frame", True), ("position", "0"), ("energy", False),
                           ("event_id", ""), ("stopped", False)):
            with self.subTest(field=key):
                self.key = "bad-" + key
                self.site = Exercise()
                self.calls.clear()
                self.site.failure = ("move", lambda receipt: {**receipt, key: value})
                self.assertIsNone(self.perform())
                state = self.saved()
                self.assertEqual(state["effects"], [])
                self.assertEqual(state["here"], "0")
                self.assertEqual(state["pending"], self.site.sent[0])
                self.check_completed_once(self.perform())

    def test_consultation_timeout_cannot_trigger_repeated_consultation_or_custody(self):
        def lost(role, facts, revision):
            self.calls.append((role, revision))
            raise TimeoutError("unknown advice result")

        with self.assertRaises(TimeoutError):
            self.perform(ask=lost)
        before = deepcopy(self.site.sent)
        with self.assertRaisesRegex(ValueError, "unresolved_consultation"):
            self.perform(ask=lost)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.site.sent, before)
        self.assertEqual(self.site.audit()["picks"], 0)

    def test_new_station_snapshot_invalidates_pending_choice(self):
        def changed(*args):
            choice = self.choose(*args)
            self.site.alter_view = lambda view: view.update(observed_change=True)
            return choice

        report = self.perform(ask=changed)
        self.assertEqual(report["refusal"], "stale_proposal")
        self.assertEqual(report["here"], "0")
        self.assertIsNone(report["transfer"])
        self.assertEqual(self.site.audit()["picks"], 0)

    def test_forged_inspection_cannot_influence_custody(self):
        # Authentic operation ID, plausible new event and valid pose, but a different
        # observation than the one retained by the original operation owner.
        def forged(receipt):
            receipt["event_id"] = "fabricated-event"
            receipt["value"] = "本站缺记号笔，请尽快补领。"
            return receipt

        self.site.failure = ("inspect", forged)
        initial = self.perform()
        self.assertIsNone(initial)
        self.assertEqual(self.site.audit()["picks"], 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.saved()["pending"], self.site.sent[-1])
        self.check_completed_once(self.perform())

    def test_invalid_authoritative_lookup_cannot_close_a_pending_effect(self):
        self.site.failure = ("place", lambda receipt: None)
        self.assertIsNone(self.perform())
        before = self.saved()
        original = self.site.query
        op = before["pending"]["operation_id"]
        sent = deepcopy(self.site.sent)
        for key, value in (("event_id", before["effects"][0]["event_id"]), ("frame", True),
                           ("energy", 0), ("position", "other"), ("stopped", False),
                           ("command", dict(before["pending"], operation_id="another-request"))):
            with self.subTest(key=key):
                self.site.query = lambda lookup: {**original(lookup), key: value}
                self.assertIsNone(self.perform())
                self.assertEqual(self.site.lookups[-1], op)
                self.assertEqual(self.saved(), before)
                self.assertEqual(self.site.sent, sent)
        self.site.query = original
        self.check_completed_once(self.perform())

    def test_denied_transfer_cannot_be_granted_by_matching_evidence(self):
        def restrict(view):
            for entity in view["entities"]:
                if entity["label"] == "工作站":
                    entity["denied"] = ["place"]

        self.site.alter_view = restrict
        report = self.perform()
        self.assertEqual(report["refusal"], "forbidden_transfer")
        self.assertIsNone(report["transfer"])
        self.assertTrue(self.site.audit()["returned"])
        self.assertEqual(self.site.audit()["picks"], 0)
        self.assertEqual(self.site.audit()["unauthorized"], 0)

    def test_changed_quotation_is_rejected_before_custody(self):
        def misquoted(*args):
            result = self.choose(*args)
            result["findings"][0]["evidence"] += "另有需求"
            return result

        report = self.perform(ask=misquoted)
        self.assertEqual(report["refusal"], "unverified_quotes")
        self.assertIsNone(report["transfer"])
        self.assertEqual(self.site.audit()["picks"], 0)
        self.assertTrue(self.site.audit()["returned"])

    def test_check_only_never_invokes_supply_or_consultation(self):
        self.assignment.update(order="检查所有工作站后回桩。", goals=["inspect:工作站", "home"])
        result = self.perform()
        self.assertEqual(result["effects"], self.site.receipts)
        self.assertEqual(self.calls, [])
        self.assertEqual(result["here"], "0")
        self.assertTrue(self.site.audit()["evidence_complete"])
        self.assertEqual(self.site.audit()["picks"], 0)
        self.assertEqual(self.site.audit()["places"], 0)
