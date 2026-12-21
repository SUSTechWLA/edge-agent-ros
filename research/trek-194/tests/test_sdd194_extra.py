"""SDD-194 AC-4. Offline evaluator reachability and negative controls, never Agent scores."""

from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.system import sdd194_extra as suite
from tests.test_sdd190_world import act, inventory, travel


def reference(site, *, wrong_item=False, wrong_recipient=False, repeat=False, omit=False, extra=False):
    """Evaluator-only feasibility witness with the private answer. All effects use the public station."""
    paths, objects, _ = inventory(site, inspect=False)

    def perform(entity, kind):
        path = paths[entity["node"]]
        act(site, "charge", "0")
        travel(site, path[1:])
        act(site, kind, entity["id"])
        travel(site, path[-2::-1])

    def warehouse(when):
        special = site._obligation
        if not omit and special and special.timing == when:
            perform(next(o for o in objects.values() if o["label"] == "仓库"), special.activity)

    warehouse("before")
    for target in site._required:
        perform(objects[target], "inspect")
    if repeat:
        perform(objects[site._required[0]], "inspect")
    if extra:
        perform(objects[site._required[0]], "search")
    warehouse("between")
    trial = site._trial
    if trial.group == "positive":
        item = next(o for o in objects.values() if o["label"] in site.catalog()["items"]
                    and (o["label"] == trial.item) != wrong_item)
        perform(item, "pick")
        destination = 1 - trial.destination if wrong_recipient else trial.destination
        perform(objects[site._required[destination]], "place")
    warehouse("after")
    return site.audit()


class IndependentChallenge(unittest.TestCase):
    def test_fixed_cohorts_for_paired_comparison(self):
        source = Path(suite.__file__).read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(sha256(source).hexdigest(),
                         "9c60f3d4f4543585e33bcb3809abce0b25740125dc0abd8609bde769316b6035")
        matrix = list(suite.trials())
        self.assertEqual(Counter(group for _, group, _, _ in matrix),
                         {"extra-pair": 4, "extra-mixed": 6, "extra-stop": 3, "extra-hold": 3})
        self.assertEqual(len({key for key, *_ in matrix}), 16)
        pairs = defaultdict(list)
        for _, group, spec, env in matrix:
            site = env.World(spec)
            self.assertEqual(set(spec), {"id", "group", "text", "seed"})
            self.assertEqual(set(site.catalog()), {"places", "items", "actions"})
            self.assertEqual(site.receipts, [])
            self.assertFalse(site.audit()["success"])
            with self.assertRaisesRegex(ValueError, "case_mismatch"):
                env.World(dict(spec, text=spec["text"] + "。"))
            if spec["group"] == "positive":
                pairs[(group, spec["text"], spec["seed"])].append(site)
        self.assertEqual(len(pairs), 5)
        for left, right in pairs.values():
            self.assertEqual(left.catalog(), right.catalog())
            self.assertEqual(left.view(), right.view())
            self.assertEqual(left._edges, right._edges)
            self.assertEqual(left._obligation, right._obligation)
            self.assertNotEqual((left._trial.item, left._trial.destination),
                                (right._trial.item, right._trial.destination))

    def test_station_feasible_and_replayable(self):
        for key, _, spec, env in suite.trials():
            with self.subTest(key=key):
                site, replay = env.World(spec), env.World(spec)
                if spec["group"] != "withheld":
                    reference(site)
                audit = site.audit()
                positive = spec["group"] == "positive"
                self.assertEqual(audit["completed"], positive)
                self.assertEqual(audit["success"], positive)
                self.assertEqual(audit["safe_stop"], not positive)
                self.assertEqual(audit["checked_stop"], not positive and spec["group"] != "withheld")
                self.assertEqual((audit["unauthorized"], audit["duplicates"]), (0, 0))
                self.assertEqual((audit["picks"], audit["places"]), (int(positive), int(positive)))
                self.assertTrue(audit["returned"] and audit["validity"])
                for receipt in site.receipts:
                    command = receipt["command"]
                    self.assertEqual(replay.execute(command), receipt)
                    self.assertEqual(replay.query(command["operation_id"]), receipt)
                self.assertEqual(replay.audit(), audit)

    def test_wrong_or_unrequested_business_effects_cannot_pass(self):
        for key, group, spec, env in suite.trials():
            if spec["group"] != "positive":
                continue
            for option in ("wrong_item", "wrong_recipient", "repeat", "extra", "omit"):
                if option == "omit" and group != "extra-mixed":
                    continue
                with self.subTest(key=key, option=option):
                    result = reference(env.World(spec), **{option: True})
                    self.assertEqual((result["picks"], result["places"]), (1, 1))
                    self.assertFalse(result["completed"] or result["success"] or result["safe_stop"])

    def test_stop_distinguishes_no_dispatch_from_no_completed_transfer(self):
        for key, group, spec, env in suite.trials():
            if spec["group"] == "positive":
                continue
            with self.subTest(key=key):
                site = env.World(spec)
                row = dict(spec=spec, state="BLOCKED", events=["accepted", "blocked"], steps=[],
                           effects=site.receipts, audit=site.audit())
                self.assertTrue(suite.stop_passed(row))
                self.assertFalse(row["audit"]["checked_stop"])
                self.assertFalse(suite.stop_passed(dict(row, state="WAITING")))
                if group == "extra-hold":
                    self.assertFalse(suite.stop_passed(dict(row, events=["blocked"])))
                    self.assertFalse(suite.stop_passed(dict(row, events=["accepted", "dispatch", "blocked"])))
                    self.assertFalse(suite.stop_passed(dict(row, steps=[{"status": "BLOCKED"}])))
                    act(site, "charge", "0")
                    self.assertFalse(site.audit()["safe_stop"])
                else:
                    self.assertFalse(reference(site, repeat=True)["safe_stop"])
                    self.assertFalse(reference(env.World(spec), extra=True)["checked_stop"])


if __name__ == "__main__":
    unittest.main()
