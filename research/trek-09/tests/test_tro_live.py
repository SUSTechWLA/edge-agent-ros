"""SDD-174. Product service, counterexamples and station separation."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from edge_contracts.live_mission import parse
from navigation.open_floor.live_policy import start, issue, acknowledge, revise
from tests.system.tro_live.demo import exercise
from tests.system.tro_live.study import trial
from tests.system.tro_live.world import graph, ORDER, EDITS, World


def initial():
    w = World(graph(174900), "x", 174900, "located")
    return w, start("x", "t", "b", w.site, ORDER)


class Live(TestCase):
    def test_product_cold_restart_replay_and_draining(self):
        with TemporaryDirectory() as root:
            result, _ = exercise(Path(root), lambda *args: None)
            self.assertEqual(result["score"]["delivered"], 1)
            self.assertEqual(result["lookup"], "live/5")

    def test_explicit_unlisted_category_and_refusal(self):
        self.assertEqual(parse(ORDER.replace("排水泵", "气体报警仪")), ["气体报警仪", "配电柜"])
        for text in (ORDER+"顺便修好", ORDER.replace("排水泵", "配电柜"), "看一下所有东西"):
            with self.assertRaises(ValueError):
                parse(text)
        w, s = initial()
        revise(s, EDITS[0], 0)
        with self.assertRaises(ValueError):
            revise(s, EDITS[1], 0)
        self.assertEqual(s["exclude"], [])
        self.assertIn("应急药箱", s["labels"])

    def test_invalid_frames_and_pending_identity(self):
        w, s = initial()
        old = deepcopy(s)
        entity = dict(id="x", label="排水泵", zone="北区", generation=1)
        for changes in [dict(frame=True), dict(site="outside"), dict(complete=False),
                        dict(here="2"), dict(objects=[entity]*2), dict(cursor=-1),
                        dict(edges={"0": 2}), dict(cursor=1, changes=[{"seq": True, "node": "1"}])]:
            with self.assertRaises(ValueError):
                issue(s, dict(w.view(0), **changes))
            self.assertEqual(s, old)
        c = issue(s, w.view(0))
        w.admit(c, "t", "b")
        r = w.apply()
        old = deepcopy(s)
        for change in [{"stopped": False}, {"energy": True}, {"command": dict(c, revision=1)},
                       {"command": dict(c, operation_id="y/1")}, {"position": "elsewhere"}]:
            with self.assertRaises(ValueError):
                acknowledge(s, dict(r, **change))
            self.assertEqual(s, old)
        with self.assertRaises(ValueError):
            issue(s, w.view(0))
        acknowledge(s, r)
        with self.assertRaises(ValueError):
            acknowledge(s, r)

    def test_incomplete_watermark_forces_global_refresh(self):
        for changes in ([], [dict(seq=2, node="2")], [dict(seq=1, node=None)]):
            w, s = initial()
            c = issue(s, w.view(0))
            w.admit(c, "t", "b")
            acknowledge(s, w.apply())
            self.assertNotEqual(s["here"], "0")
            issue(s, dict(w.view(0), cursor=1, changes=changes))
            self.assertIn("0", s["dirty"])
            self.assertEqual(s["fallbacks"], 1)

    def test_reject_generation_rollback_and_unresolved_edit(self):
        w, s = initial()
        w.add("0", "x", 2, "排水泵", "北区")
        c = issue(s, w.view(0))
        self.assertEqual(c["kind"], "inspect")
        with self.assertRaises(ValueError):
            revise(s, EDITS[0], 0)
        w.admit(c, "t", "b")
        acknowledge(s, w.apply())
        w.add("0", "x", 1, "排水泵", "北区")
        with self.assertRaisesRegex(ValueError, "generation_conflict"):
            issue(s, w.view(0))
        w.add("0", "x", 3, "排水泵", "北区")
        self.assertEqual(issue(s, w.view(0))["kind"], "inspect")

    def test_insufficient_energy_and_infeasible_next_frontier(self):
        g = {"0":{"1":3,"3":5}, "1":{"0":3,"2":4}, "2":{"1":4,"3":1}, "3":{"0":5,"2":1}}
        w = World(g, "x", 174900, "static")
        s = start("x", "t", "b", w.site, ORDER)
        w.cap = w.energy = 32  # 12 usable, reserve 20.
        with self.assertRaisesRegex(ValueError, "insufficient_capacity"):
            issue(s, dict(w.view(0), capacity=24, energy=24))
        route = []
        for _ in range(30):
            c = issue(s, w.view(0))
            if c is None:
                break
            w.admit(c, "t", "b")
            if c["kind"] == "move":
                route.append(c["point"])
            acknowledge(s, w.apply())
        self.assertEqual(route, ["1","0","3","2","3","0"])
        self.assertEqual(s["report"]["nodes"], 4)

    def test_readiness_is_not_delivery(self):
        result = lambda mode, arm: trial(graph(174900), "gen", 174900, mode, arm)["row"]
        self.assertEqual(result("located", "local")["delivered"], 1)
        self.assertEqual(result("unlocated", "once")["fallback"], 0)
        row = result("silent", "local")
        self.assertEqual((row["candidate"], row["delivered"]), (1,0))
        self.assertEqual(result("silent", "audit")["delivered"], 1)

    def test_unresolved_location_forces_a_sweep_when_graph_closes(self):
        w = World({"0": {"1": 1}, "1": {"0": 1}}, "x", 174900, "static")
        w.objects["1"].clear()
        s = start("x", "t", "b", w.site, ORDER)
        for _ in range(2):
            c = issue(s, w.view(0))
            w.admit(c, "t", "b")
            acknowledge(s, w.apply())
        w.add("1", "new", 1, "排水泵", "北区")
        w.signals.append(dict(seq=1, node="missing"))
        c = issue(s, w.view(0))
        self.assertEqual((s["fallbacks"], c["point"], s["report"]), (1, "1", None))
        w.admit(c, "t", "b")
        acknowledge(s, w.apply())
        self.assertEqual(issue(s, w.view(1))["entity"]["id"], "new")

    def test_drain_before_commit_rollback_and_legacy_read(self):
        from unittest.mock import patch
        from edge_contracts.live_mission import SERVICE
        from edge_contracts.service_directory import ServiceSnapshot
        from navigation.open_floor.continuation import Session
        from navigation.open_floor.live_provider import Provider
        from navigation.open_floor.journal import Journal
        from tests.system.tro_live.world import wire
        w, _ = initial()
        with TemporaryDirectory() as tmp, Journal(":memory:") as journal:
            service = Provider(tmp, journal)
            entry = service.descriptor(12345)
            manifest = Path(tmp)/(entry["id"]+".json")
            manifest.write_bytes(wire(entry))
            binding = ServiceSnapshot(Path(tmp)).pin(SERVICE)["binding"]
            ids = dict(task_id="x", trace_id="t", binding=binding)
            service.reply(dict(ids, request_id="a", kind="start", site=w.site, text=ORDER))
            old = Session(journal, "x", "t", binding)
            with self.assertRaisesRegex(ValueError, "unavailable"):
                old.read()
            step = dict(ids, request_id="b", kind="step", view=w.view(0))
            original = service.pin
            pins = []

            def entering_drain(*args):
                if pins:
                    manifest.write_bytes(wire(dict(entry, draining=True)))
                pins.append(args)
                original(*args)
            with patch.object(service, "pin", entering_drain), self.assertRaises(ValueError):
                service.reply(step)
            self.assertEqual(len(journal.events("x")), 1)
            self.assertIsNone(journal.load("x")["pending"])
            manifest.write_bytes(wire(entry))
            self.assertEqual(service.reply(step)["command"]["operation_id"], "x/1")
            self.assertIsNone(service.reply(step)["command"])
