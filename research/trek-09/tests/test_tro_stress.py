"""SDD-172. Adversarial replays use the same production continuation session as the study."""
from copy import deepcopy
from itertools import product
import unittest

from tests.system.tro_stress import review, run


def plan(arm="clean", timing="after_check", family=run.SEARCH):
    return dict(seed=172000, family=family, timing=timing, arm=arm)


class StressStudy(unittest.TestCase):
    def test_full_factorial_and_unpaired_rejection(self):
        cases = list(run.design())
        keys = {(p["seed"], p["family"], p["timing"], p["arm"]) for p in cases}
        self.assertEqual(len(cases), 2016)
        self.assertEqual(keys, set(product(range(172000, 172048), run.FAMILIES, run.TIMES, run.ARMS)))
        with self.assertRaisesRegex(ValueError, "unpaired"):
            review.summarize(cases[:-1])
        with self.assertRaisesRegex(ValueError, "unpaired"):
            review.summarize([cases[1], *cases[1:]])

    def test_registry_reads_only_visible_and_correctly_bound_entities(self):
        view = dict(site="v1", entities=[dict(id="seen", node="7", group="red")])
        truth = dict(id="seen", site="v1", node="7", group="blue")
        calls, cache = [], {}

        def read(key):
            calls.append(key)
            return truth

        for _ in range(2):
            self.assertEqual(run.bind(view, read, cache)["entities"][0]["group"], "blue")
        self.assertEqual(calls, ["seen"])
        self.assertEqual(view["entities"][0]["group"], "red")
        for invalid in [None, {}, dict(truth, id="other"), dict(truth, site="v2"),
                        dict(truth, node="8"), dict(truth, group=" ")]:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "unbound_registry"):
                run.bind(view, lambda _: invalid, {})
        with self.assertRaisesRegex(ValueError, "unbound_registry"):
            run.bind(dict(view, site="v2"), read, cache)

    def test_two_directions_with_and_without_an_edit(self):
        for family, timing in product(run.FAMILIES, run.TIMES):
            results = {}
            for arm in run.ARMS:
                p = plan(arm, timing, family)
                results[arm] = r = review.score(p, run.trial(p))
                self.assertTrue(r["truthful_report"])
                if timing == "unchanged":
                    self.assertTrue(r["accepted"])
                    self.assertTrue(r["final_only"])
                if timing == "after_check":
                    self.assertEqual(r["legitimate_excluded"], 1)
                    self.assertFalse(r["final_only"])
            self.assertTrue(results["clean"]["accepted"])
            for direction in run.DIRECTIONS:
                local, registry, common = (results[direction+"_"+m] for m in run.METHODS)
                with self.subTest(family=family, timing=timing, direction=direction):
                    self.assertEqual(registry["path"], results["clean"]["path"])
                    self.assertTrue(registry["accepted"])
                    self.assertEqual(local["path"], common["path"])
                    self.assertEqual(local["accepted"], common["accepted"])
                    self.assertEqual(registry["registry_reads"], common["registry_reads"])
                    self.assertGreater(registry["registry_reads"], 0)
                    if timing != "unchanged":
                        self.assertEqual(local["accepted"], local["affected_checked_prior"])
                        self.assertEqual(local["missing"], int(direction == "hide" and not local["accepted"]))
                        self.assertEqual(local["unauthorized"], int(direction == "include" and not local["accepted"]))

    def test_first_move_uses_old_authority_before_new_ack(self):
        p = plan(timing="first_move")
        row = run.trial(p)
        first, second = row["records"][:2]
        self.assertEqual(first["receipt"]["command"]["revision"], 0)
        self.assertEqual(first["ack"]["revision"], 1)
        self.assertEqual(second["receipt"]["command"]["revision"], 1)
        self.assertTrue(review.score(p, row)["accepted"])
        second["receipt"]["command"]["revision"] = 0
        with self.assertRaisesRegex(ValueError, "wrong_operation"):
            review.score(p, row)

    def test_bad_replay_is_rejected(self):
        p = plan("hide_registry")
        row = run.trial(p)
        with self.assertRaisesRegex(ValueError, "wrong_input"):
            review.score(plan(), row)
        for path, value, message in [
            (("records", 0, "receipt", "event_id"), "wrong-id", "wrong_receipt"),
            (("records", 0, "ack", "revision"), 1, "bad_ack"),
            (("records", 0, "used"), "wrong-view", "wrong_observation"),
            (("amendment", "reply", "revision"), 2, "bad_edit"),
            (("amendment", "trigger"), "unknown", "bad_edit"),
            (("registry_reads",), 0, "extra_data"),
            (("commits",), row["commits"] + 1, "event_count"),
        ]:
            changed = deepcopy(row)
            target = changed
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                review.score(p, changed)
        row["records"].pop(0)
        with self.assertRaisesRegex(ValueError, "wrong_observation"):
            review.score(p, row)

    def test_even_a_legitimate_prefix_must_be_reported(self):
        p = plan()
        row = run.trial(p)
        self.assertTrue(review.score(p, row)["accepted"])
        key = next(r["receipt"]["command"]["entity"] for r in row["records"]
                   if r["receipt"]["command"]["entity"])
        del row["report"]["items"][key]
        bad = review.score(p, row)
        self.assertFalse(bad["truthful_report"])
        self.assertFalse(bad["accepted"])
        self.assertEqual(bad["missing"], 0)


if __name__ == "__main__":
    unittest.main()
