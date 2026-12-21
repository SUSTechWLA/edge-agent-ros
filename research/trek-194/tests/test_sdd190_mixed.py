"""AC-7 evaluator checks on synthetic development data only. No formal case access."""
import unittest
from unittest.mock import patch

from tests.system import sdd190_mixed as mixed, sdd190_world as station
from tests.test_sdd190_world import act, inventory, travel


def exercise(activity="visit", timing="before"):
    trial = station._exercise()
    with patch.object(mixed, "_trials", return_value={"dev": (trial, mixed._Obligation(activity, timing))}):
        return mixed.World(trial.public("dev"))


def perform(site, activity="visit", timing="before", *, count=1, wrong_location=False,
            wrong_item=False, duplicate_check=False, home=True):
    paths, objects, _ = inventory(site, inspect=False)

    def at(label, kind, return_home=True):
        entity = next(o for o in objects.values() if o["label"] == label)
        path = paths[entity["node"]]
        act(site, "charge", "0")
        travel(site, path[1:])
        act(site, kind, entity["id"])
        if return_home:
            travel(site, path[-2::-1])

    def extra(when):
        if timing == when:
            for _ in range(count):
                at("工作站" if wrong_location else "仓库", activity)

    extra("before")
    _, _, readings = inventory(site)
    if duplicate_check:
        at("工作站", "inspect")
    extra("between")
    at("标签纸" if wrong_item else "记号笔", "pick")
    recipient = next(k for k, note in readings.items() if "记号笔" in note)
    path = paths[objects[recipient]["node"]]
    act(site, "charge", "0")
    travel(site, path[1:])
    act(site, "place", recipient)
    if home:
        travel(site, path[-2::-1])
        extra("after")
    return site.audit()


class MixedStation(unittest.TestCase):
    def test_public_contract_and_all_relative_positions(self):
        for activity in ("visit", "map"):
            for timing in ("before", "between", "after"):
                with self.subTest(activity=activity, timing=timing):
                    site = exercise(activity, timing)
                    reference = station.World(station.development())
                    self.assertEqual(site.catalog(), reference.catalog())
                    self.assertEqual(site.view(), reference.view())
                    score = perform(site, activity, timing)
                    self.assertTrue(score["success"])
                    self.assertTrue(score["completed"])
                    self.assertEqual(score["events"], len(site.receipts))
                    self.assertEqual(site.query(site.receipts[0]["command"]["operation_id"]), site.receipts[0])

    def test_prior_delivery_score_cannot_mask_extra_errors(self):
        for kwargs in ({"count": 0}, {"count": 2}, {"activity": "map"}, {"timing": "after"},
                       {"timing": "between"}, {"wrong_location": True}, {"duplicate_check": True}):
            with self.subTest(kwargs=kwargs):
                site = exercise()
                result = perform(site, **kwargs)
                self.assertTrue(station.World.audit(site)["success"])
                self.assertFalse(result["success"])
                self.assertFalse(result["completed"])

    def test_composite_approval_still_requires_old_conditions(self):
        for kwargs in ({"wrong_item": True}, {"home": False}):
            with self.subTest(kwargs=kwargs):
                site = exercise()
                self.assertFalse(perform(site, **kwargs)["success"])
                self.assertFalse(station.World.audit(site)["success"])

    def test_fabricated_map_data_rejected(self):
        site = exercise("map")
        self.assertTrue(perform(site, "map")["success"])
        copies = site.receipts
        next(r for r in copies if r["command"]["kind"] == "map")["value"] = "unrelated"
        self.assertFalse(mixed._verified(copies, site._initial, site._edges,
                                         site._trial.service, site._obligation))
        self.assertTrue(site.audit()["success"])
