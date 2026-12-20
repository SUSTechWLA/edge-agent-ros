"""SDD-168. Mission semantics, compatibility and hidden-truth checks."""
from copy import deepcopy
import unittest

from navigation.open_floor import continuation as m
from navigation.open_floor.journal import Journal
from tests.system.tro_mission.run import plan, trial, scored
from tests.system.tro_mission.world import NAV, SEARCH, INSPECT, TEXT, truth, Station
from tests.system.tro_adjudicate import adjudicate


class MissionTest(unittest.TestCase):
    def setUp(self):
        self.db = Journal(":memory:")
        self.addCleanup(self.db.__exit__,None,None,None)
        self.owner = m.Session(self.db,"t","t-trace","station-1")
        self.action = self.owner.request
        scene = truth("development-A",23,INSPECT)
        self.station = Station(scene,"t")
        self.action("s","start",text=TEXT[INSPECT],site=scene["site"])

    def step(self):
        return self.action("step","step",view=self.station.view())

    def test_ac1_design(self):
        cells = list(plan("development"))
        self.assertEqual((len(cells),len(set(c["pair_id"] for c in cells))),(144,36))
        self.assertEqual({c["task_family"] for c in cells},{NAV,SEARCH,INSPECT})
        self.assertEqual(len(list(plan("generated"))),2304)

    def test_ac2_paired_controls_and_discovery(self):
        for p in plan("development"):
            if p["layout"] != "development-B":
                continue
            with self.subTest(cell=p["trial_id"]):
                row = trial(p)
                v = scored(row)
                self.assertEqual(v["success"],adjudicate(row,p)["success"])
                cursor = p["method"]=="cursor_only" and p["intervention"] in ("both","interrupt")
                queued = p["method"]=="queue_only" and p["intervention"] in ("both","edit") and p["task_family"]!=NAV
                self.assertEqual(v["success"],not (cursor or queued))
                self.assertEqual(v["duplicate_effects"],0)

    def test_ac3_cancel_requires_stop_and_no_effect(self):
        cmd = self.step()
        self.station.accept(cmd,0)
        receipt = self.station.effect(cancel=True)
        for field in ("stopped","no_effect"):
            with self.assertRaises(ValueError):
                self.action("cancel","ack",witness=dict(receipt,**{field:False}))
            self.assertEqual(self.owner.read()["pending"],cmd)
        self.action("cancel","ack",witness=receipt)
        self.assertEqual(self.owner.read()["frame"],0)
        self.assertNotEqual(self.action("new","step",view=self.station.view())["operation_id"],cmd["operation_id"])

    def test_ac3_receipt_replay_and_revision_are_separate(self):
        cmd = self.step()
        self.station.accept(cmd,0)
        self.assertEqual(self.action("edit","edit",text="跳过东区",revision=0)["revision"],1)
        self.assertEqual(self.step(),cmd)
        with self.assertRaises(ValueError):
            self.action("edit","edit",text="优先检查西区",revision=0)
        with self.assertRaises(ValueError):
            self.action("late","edit",text="优先检查西区",revision=0)
        with self.assertRaises(ValueError):
            self.action("next","step",view=self.station.view())
        w = self.station.effect()
        for replacement in (dict(cmd,task_id="other"),dict(cmd,revision=1),dict(cmd,operation_id="t/2")):
            with self.assertRaises(ValueError):
                self.action("ack","ack",witness=dict(w,command=replacement))
        with self.assertRaises(ValueError):
            m.Session(self.db,"t","t-trace","other").read()
        self.owner.draining = True
        with self.assertRaises(ValueError):
            self.step()
        self.assertEqual(self.action("ack","ack",witness=w),self.action("ack","ack",witness=w))
        self.assertEqual(len(self.db.events("t")),4)
        self.assertEqual(self.station.accepted,["t/1"])

    def test_ac4_damaged_records(self):
        cell = next(c for c in plan("development") if c["method"]=="trek")
        row = trial(cell)
        self.assertTrue(adjudicate(row,cell)["success"])
        for name,new in (("text","stop"),("world_sha256","0"*64),("trial_id","unrelated"),
                         ("duration_ms",5001),("report",{}),("observations",[]),("receipts",[None])):
            self.assertFalse(adjudicate(dict(row,**{name:new}),cell)["success"])
        changed = deepcopy(row)
        changed["observations"][-1]["frame"] += 1
        self.assertFalse(adjudicate(changed,cell)["success"])

    def test_ac4_clock_and_window(self):
        cell = next(c for c in plan("development") if c["method"]=="trek" and c["intervention"]=="both")
        row = trial(cell)
        self.assertTrue(adjudicate(row,cell)["success"])
        for change in ({"restart":"before"}, {"commit_ns":-1}, {"accepted_ns":row["commit_ns"]+1},
                       {"timing":[-1]}, {"timing":[]}, {"duration_ms":0}):
            self.assertFalse(adjudicate(dict(row,**change),cell)["success"])

    def test_ac5_charge_return_direction_and_cross_task_isolation(self):
        other = m.Session(self.db,"U","T","station-1")
        other.request("s","start",text=TEXT[SEARCH],site="unrelated")
        self.step()
        self.assertIsNone(other.read()["pending"])
        cell = next(c for c in plan("development") if c["trial_id"]=="T07-021")
        r = trial(cell)
        self.assertTrue(scored(r)["success"])
        self.assertGreater(scored(r)["charges"],0)
