"""SDD-167. Recovery, isolation, map replay and independent floor scoring."""
from copy import deepcopy
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from edge_contracts.service_directory import ServiceSnapshot
from exploration.survey_strategy import frontier
from navigation.open_floor import policy, SERVICE
from navigation.open_floor.journal import Journal
from navigation.open_floor.provider import Provider
from navigation.open_floor.revisit import Revisit
from tests.system.sdd161_world import World
from tests.system.tro_navigation import discovery, inspection
from tests.system.tro_navigation import pilot_review, pilot
from tests.test_sdd161_provider import DEPENDENCY, frame


def observation(seq, *, complete=True, blocked=False):
    raw = frame()
    if blocked:
        raw["cells"][0][-1] = 100
    return dict(raw, perception=dict(sequence=seq, doors_complete=complete,
                                     obstructions=[[0, 0]] if blocked else []))


class Observations(unittest.TestCase):
    def setUp(self):
        self.state = policy.start("order", "trace", "binding", inspection.ORDER)

    def test_pause_no_map_write_or_blind_advance(self):
        s = self.state
        policy.issue(s, observation(0, blocked=True), self.fail)
        self.assertEqual(s["cells"], [-1]*49)
        self.assertFalse(s["doors"])
        self.assertEqual((s["status"], s["reason"], s["pending"]), ("ACTIVE", "awaiting_observation", None))
        before = deepcopy(s)
        for sample, code in [(observation(0), "stale_perception"), (frame(), "perception_mode_changed"),
                             (dict(observation(1), energy=19), "site_or_pose_changed")]:
            with self.assertRaisesRegex(ValueError, code):
                policy.issue(s, sample, self.fail)
            self.assertEqual(s, before)
        # A new frame that excludes an obstructed cell cannot discharge the debt.
        sample = observation(1)
        sample["cells"].pop(0)
        policy.issue(s, sample, self.fail)
        self.assertIsNone(s["pending"])
        policy.issue(s, observation(2), self.fail)
        self.assertEqual(s["pending"]["operation_id"], "order/floor/1")
        self.assertEqual(s["cells"][0], 0)
        self.assertIsNone(s["reason"])

    def test_invalid_metadata_and_retry_limit(self):
        sample = observation(0)
        for key, bad in [("doors_complete", 1), ("sequence", True), ("sequence", -1),
                         ("obstructions", [[0, 0]]), ("obstructions", [[0, 0], [0, 0]]),
                         ("obstructions", [[-1, 0]]), ("answer", 123)]:
            with self.assertRaises(ValueError):
                policy.issue(self.state, dict(sample, perception=dict(sample["perception"], **{key:bad})), self.fail)
        self.assertNotIn("map_id", self.state)
        for i in range(4):
            policy.issue(self.state, observation(i, complete=False), self.fail)
        self.assertEqual((self.state["status"], self.state["reason"]), ("BLOCKED", "observation_budget"))
        self.assertFalse(self.state["pending"])
        with self.assertRaisesRegex(ValueError, "not_dispatchable"):
            policy.issue(self.state, observation(4), self.fail)

    def test_pending_and_unmarked_conflict_still_reject(self):
        s, world = self.state, World("atrium")
        original = world.observe()
        view, _ = inspection._sample(original, original, "normal", "retry", 0)
        policy.issue(s, view, frontier)
        with self.assertRaisesRegex(ValueError, "not_dispatchable"):
            policy.issue(s, view, self.fail)
        policy.acknowledge(s, world.execute(s["pending"]))
        raw = world.observe()
        before = deepcopy(s)
        view, _ = inspection._sample(raw, original, "conflict", "retry", 1)
        with self.assertRaisesRegex(ValueError, "conflicting_door"):
            policy.issue(s, view, self.fail)
        self.assertEqual(s, before)
        view, _ = inspection._sample(raw, original, "brief_obstruction", "retry", 1)
        view["perception"]["obstructions"] = []
        with self.assertRaisesRegex(ValueError, "conflicting_static_cell"):
            policy.issue(s, view, self.fail)
        self.assertEqual(s, before)

    def test_retry_survives_journal_reopen_and_replay_does_not_reissue(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            def serve(log):
                p = Provider(root, log)
                for descriptor in (DEPENDENCY, p.descriptor(8123)):
                    (root / (descriptor["id"]+".json")).write_text(json.dumps(descriptor), encoding="utf-8")
                return p
            with Journal(root/"tmp.db") as log:
                p = serve(log)
                base = dict(task_id="o", trace_id="t", binding=ServiceSnapshot(root).pin(SERVICE)["binding"])
                p.reply(dict(base, kind="start", request_id="s", text=inspection.ORDER))
                wait = dict(base, kind="step", request_id="w", observation=observation(1, complete=False))
                self.assertIsNone(p.reply(wait)["command"])
            with Journal(root/"tmp.db") as log:
                p = serve(log)
                self.assertTrue(p.reply(wait)["replayed"])
                self.assertEqual(len(log.events("o")), 2)
                with self.assertRaisesRegex(ValueError, "stale_perception"):
                    p.reply(dict(wait, request_id="old"))
                resumed = dict(wait, request_id="r", observation=observation(2))
                self.assertEqual(p.reply(resumed)["command"]["operation_id"], "o/floor/1")
                for req in (wait, resumed):
                    answer = p.reply(req)
                    self.assertTrue(answer["replayed"])
                    self.assertEqual(answer["summary"]["operation_id"], "o/floor/1")
                    self.assertIsNone(answer["command"])
                self.assertEqual(len(log.events("o")), 3)
                other = dict(base, task_id="other", trace_id="z")
                p.reply(dict(other, kind="start", request_id="s", text=inspection.ORDER))
                self.assertEqual(p.reply(dict(other, kind="step", request_id="q",
                                              observation=frame()))["command"]["operation_id"], "other/floor/1")


class Replay(unittest.TestCase):
    def test_pilot_process_handoff_and_revision_tampering(self):
        plans = pilot.design()
        self.assertEqual(len(plans), 108)
        self.assertEqual({p["trial"] for p in plans[:96]},
                         {f"DEV-{n:02d}-{m}" for n in range(1, 25) for m in range(1, 5)})
        archive = Path(__file__).resolve().parents[1]/"docs/evidence/tro-navigation/pilot/main.jsonl.gz"
        with gzip.open(archive, "rb") as stream:
            row = next(r for r in map(json.loads, stream) if r["plan"]["trial"] == "DEV-08-1")
        self.assertTrue(pilot_review.audit(row["plan"], row)["complete"])
        changed = deepcopy(row)
        changed["records"][1]["cmd"]["revision"] = 0
        with self.assertRaisesRegex(ValueError, "wrong_effect"):
            pilot_review.audit(row["plan"], changed)
        changed = deepcopy(row)
        changed["restart"]["restored"]["pending"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "wrong_checkpoint"):
            pilot_review.audit(row["plan"], changed)
        changed = deepcopy(row)
        changed["trigger"]["reply"]["checked"] = ["never-seen"]
        with self.assertRaisesRegex(ValueError, "prefix_not_retained"):
            pilot_review.audit(row["plan"], changed)

    def test_no_unobserved_shortcut_on_return(self):
        raw = dict(width=9, height=7, cells=[0]*63, resolution=1, frame="odom", origin=[0, 0, 0])
        check = Revisit()
        def sample(x, exhausted):
            return check.update(raw, [x+.5, 3.5], .28, exhausted=exhausted)
        self.assertIsNone(sample(2, False))
        raw["cells"][27] = 100
        sample(3, False)
        sample(4, False)
        self.assertEqual(sample(5, True), [4.5, 3.5])
        unknown = dict(raw, cells=raw["cells"].copy())
        unknown["cells"][30] = -1
        self.assertIsNone(check.update(unknown, [5.5, 3.5], .28, exhausted=True))
        raw["cells"][27] = 0
        self.assertIsNone(sample(5, True))
        with self.assertRaisesRegex(ValueError, "revisit_discontinuity"):
            sample(7, True)
        with self.assertRaisesRegex(ValueError, "revisit_grid_changed"):
            check.update(dict(raw, frame="new"), [5.5, 3.5], .28, exhausted=True)

    def test_replay_independent_and_paired(self):
        for arm in discovery.CONFIRM_ARMS:
            self.assertEqual(discovery.trial(168001, "static", arm)["proposals"],
                             discovery.trial(168001, "static", arm.removesuffix("_revisit"))["proposals"])
        args = (167000, "reopen", "nearest")
        row = discovery.trial(*args)
        with patch.object(discovery, "select", side_effect=AssertionError):
            self.assertEqual(discovery.trial(*args, replay=row), row)
            for changed in (dict(row, first_seen=[0, 0, 0]), dict(row, proposals=row["proposals"][:-1]),
                            dict(row, proposals=[[0, 0]]+row["proposals"][1:]), dict(row, arm="trek")):
                with self.assertRaises(ValueError):
                    discovery.trial(*args, replay=changed)

    def test_independent_acceptance_distinguishes_silent_omission(self):
        args = ("atrium", "silent_gap", "retry")
        row = inspection.trial(*args)
        self.assertEqual(row["status"], "RETURNED")
        self.assertEqual(len(row["score"]["missing"]), 1)
        self.assertFalse(row["score"]["signed"])
        with patch.object(policy, "issue", side_effect=AssertionError):
            self.assertEqual(inspection.trial(*args, replay=row), row)
            bad = deepcopy(row)
            bad["samples"][-1]["decision"]["report"]["checks"].pop()
            with self.assertRaisesRegex(ValueError, "false_receipt"):
                inspection.trial(*args, replay=bad)
            with self.assertRaisesRegex(ValueError, "missing_observation"):
                inspection.trial(*args, replay=dict(row, samples=row["samples"][:-1]))


if __name__ == "__main__":
    unittest.main()
