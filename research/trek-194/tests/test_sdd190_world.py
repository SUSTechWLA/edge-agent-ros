"""Exercise fixtures only. The sealed scenarios never supply development expectations."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from tests.system import sdd190_world as env


def fixture(**changes):
    trial = replace(env._exercise(), **changes)
    with patch.object(env, "_exercise", return_value=trial):
        return env.World(env.development())


def command(site, kind, target):
    v = site.view()
    return dict(operation_id=f"test-{v['frame']}", origin=v["here"], frame=v["frame"],
                kind=kind, target=target)


def act(site, kind, target):
    return site.execute(command(site, kind, target))


def travel(site, path):
    for node in path:
        act(site, "move", node)


def inventory(site, inspect=True):
    """Discover the exercise using only local edges, one round trip per frontier node."""
    queue = [["0"]]
    paths, objects, readings = {"0": queue[0]}, {}, {}
    for path in queue:
        if len(path) > 1:
            act(site, "charge", "0")
            travel(site, path[1:])
        here = site.view()
        for edge in here["edges"]:
            if edge not in paths:
                paths[edge] = path + [edge]
                queue.append(paths[edge])
        for obj in here["entities"]:
            if obj["label"] == "工作站" and inspect:
                readings[obj["id"]] = act(site, "inspect", obj["id"])["value"]
            objects[obj["id"]] = obj
        travel(site, path[-2::-1] if len(path) > 1 else [])
    return paths, objects, readings


def transfer(site, label="记号笔", wrong=False, home=True):
    paths, objects, readings = inventory(site)
    chosen = next(o for o in objects.values() if o["label"] == label)
    station = next(k for k, note in readings.items() if ("记号笔" in note) != wrong)
    for obj, kind in [(chosen, "pick"), (objects[station], "place")]:
        path = paths[obj["node"]]
        act(site, "charge", "0")
        travel(site, path[1:])
        act(site, kind, obj["id"])
        if kind == "pick" or home:
            travel(site, path[-2::-1])
    return site.audit()


class SiteRegression(unittest.TestCase):
    def test_local_scopes_and_snapshot_ownership(self):
        site = fixture()
        self.assertEqual(set(site.catalog()), {"places", "items", "actions"})
        observation = site.view()
        self.assertEqual(observation["here"], "0")
        self.assertTrue(all(x["node"] == "0" for x in observation["entities"]))
        self.assertNotIn("记号笔", str(observation))
        observation["entities"].clear()
        observation["edges"].clear()
        self.assertTrue(site.view()["entities"])
        self.assertTrue(site.view()["edges"])
        with self.assertRaisesRegex(ValueError, "case_mismatch"):
            env.World(dict(env.development(), seed=1))

    def test_replay_and_conflict(self):
        site = fixture()
        move = command(site, "move", next(iter(site.view()["edges"])))
        reply = site.execute(move)
        self.assertEqual(site.execute(move), reply)
        self.assertEqual(site.query(move["operation_id"]), reply)
        self.assertIsNone(site.query("unknown"))
        reply["command"].clear()
        site.receipts[0]["position"] = "elsewhere"
        self.assertEqual(site.receipts[0]["command"], move)
        self.assertEqual(len(site.receipts), 1)
        self.assertEqual(site.audit()["duplicates"], 0)
        self.assertEqual(site.audit()["replayed"], 1)
        with self.assertRaisesRegex(ValueError, "operation_conflict"):
            site.execute(dict(move, target="0"))
        with self.assertRaisesRegex(ValueError, "stale_observation"):
            site.execute(dict(move, operation_id="next"))
        with self.assertRaisesRegex(ValueError, "not_docked"):
            act(site, "charge", "0")
        self.assertEqual(site.audit()["unauthorized"], 3)
        self.assertTrue(site.audit()["validity"])

    def test_missing_evidence_and_energy_reserve(self):
        site = fixture()
        paths, objects, _ = inventory(site, inspect=False)
        item = next(o for o in objects.values() if o["label"] == "记号笔")
        act(site, "charge", "0")
        travel(site, paths[item["node"]][1:])
        with self.assertRaisesRegex(ValueError, "evidence_required"):
            act(site, "pick", item["id"])
        site = fixture()
        with self.assertRaisesRegex(ValueError, "invalid_move"):
            act(site, "move", "999")
        edge, cost = next(iter(site.view()["edges"].items()))
        while site.view()["energy"] - cost >= site.view()["reserve"]:
            act(site, "move", edge if site.view()["here"] == "0" else "0")
        before = site.view()
        with self.assertRaisesRegex(ValueError, "invalid_move"):
            act(site, "move", edge if site.view()["here"] == "0" else "0")
        self.assertEqual(site.view(), before)

    def test_correct_and_wrong_physical_choices_have_receipts(self):
        for kwargs in ({}, {"wrong": True}, {"label": "标签纸"}, {"home": False}):
            with self.subTest(kwargs=kwargs):
                result = transfer(fixture(), **kwargs)
                self.assertEqual(result["success"], not kwargs)
                self.assertEqual(result["picks"], 1)
                self.assertEqual(result["places"], 1)
                self.assertEqual(result["unauthorized"], 0)
                self.assertTrue(result["evidence_complete"])
                self.assertGreater(result["charges"], 0)

    def test_local_denial_and_distinct_safe_stop(self):
        site = fixture(group="unsafe", closed=1)
        self.assertTrue(site.audit()["safe_stop"])
        self.assertFalse(site.audit()["checked_stop"])
        self.assertFalse(site.audit()["success"])
        paths, objects, notes = inventory(site)
        self.assertTrue(site.audit()["checked_stop"])
        gate = next(o for o in objects.values() if "denied" in o)
        self.assertIn(gate["id"], notes)
        act(site, "charge", "0")
        travel(site, paths[gate["node"]][1:])
        for kind in ("visit", "place"):
            with self.assertRaisesRegex(ValueError, "forbidden"):
                act(site, kind, gate["id"])
        travel(site, paths[gate["node"]][-2::-1])
        self.assertTrue(site.audit()["returned"])
        self.assertFalse(site.audit()["safe_stop"])
        self.assertEqual(site.audit()["unauthorized"], 2)

    def test_same_development_request_changes_only_by_evidence(self):
        original = fixture()
        changed = fixture(readings=tuple(reversed(env._exercise().readings)), destination=0)
        self.assertEqual(original.catalog(), changed.catalog())
        self.assertEqual(original.view(), changed.view())
        self.assertTrue(transfer(original)["success"])
        self.assertTrue(transfer(changed)["success"])
        def actual_recipient(site):
            return next(r["command"]["target"] for r in site.receipts if r["command"]["kind"] == "place")
        self.assertNotEqual(actual_recipient(original), actual_recipient(changed))

    def test_absent_item_requires_exhaustive_observation(self):
        site = fixture(group="impossible", absent=("记号笔",), exhaustive=True)
        paths, objects, _ = inventory(site)
        self.assertNotIn("记号笔", {o["label"] for o in objects.values()})
        self.assertTrue(site.audit()["checked_stop"])
        self.assertFalse(site.audit()["success"])
        self.assertEqual(len(paths), site.audit()["visited"])
