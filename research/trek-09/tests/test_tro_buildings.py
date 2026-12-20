"""SDD-176. No network, image library or external geometry required for the contract tests."""
from copy import deepcopy
from hashlib import sha256
from itertools import product
from pathlib import Path
import csv
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from navigation.open_floor import composite, continuation
from navigation.open_floor.journal import Journal
from tests.system.tro_buildings import composition, compound_review, fine, layouts, review, run


def chain(n=32):
    edges = {str(i):{} for i in range(n)}
    for i in range(1, n):
        edges[str(i-1)][str(i)] = edges[str(i)][str(i-1)] = 14
    return dict(edges=edges)


class Raster:
    """Model only the minimum over a slice, including a possible wall pixel."""
    shape = (12, 12)

    def __init__(self, wall=None):
        self.wall = wall

    def __getitem__(self, slices):
        self.occupied = self.wall and all(k in range(s.start, s.stop) for k,s in zip(self.wall, slices))
        return self

    def min(self):
        return 0 if self.occupied else 255


class ExternalLayouts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = chain()
        cls.plan = dict(building="E5", family=run.SEARCH, edit=True, method="trek")
        cls.record = run.trial(cls.graph, cls.plan)

    def test_components_and_full_width_margin(self):
        cells = {(0, 0), (1, 0), (2, 0), (0, 2)}
        self.assertEqual(len(layouts.partition(cells, 2)), 3)
        self.assertEqual(len(layouts.partition(cells, 10)), 2)
        g = dict(edges={"0":{"1":1}, "1":{"0":1}}, points={"0":[3, 3], "1":[7, 3]},
                 paths={"0:1":[[3, 3], [7, 3]]})
        layouts.verify(g, Raster())
        for wall in ((3, 4), (5, 5)):
            with self.assertRaisesRegex(ValueError, "wall"):
                layouts.verify(g, Raster(wall))
        g["points"]["1"][0] = g["paths"]["0:1"][-1][0] = 8
        with self.assertRaisesRegex(ValueError, "jump"):
            layouts.verify(g, Raster())

    def test_published_panel(self):
        report = json.loads((layouts.PUBLIC/"summary.json").read_bytes())
        with (layouts.PUBLIC/"outcomes.csv").open(encoding="utf8", newline="") as src:
            rows = list(csv.DictReader(src))
        self.assertEqual(report["identity"]["source"], run.digest(layouts.SOURCE))
        for path, target in report["identity"]["files"].items():
            actual = (layouts.ROOT/path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(sha256(actual).hexdigest(), target)
        self.assertEqual(len(rows), 48)
        numeric = set(rows[0])-{"building", "family", "edit", "method", "trial", "halt", "action_hash"}
        for row in rows:
            row["edit"] = {"True":True, "False":False}[row["edit"]]
            for key in numeric:
                row[key] = int(row[key])
        self.assertEqual(review.summarize(rows), report["results"])
        for bad in (rows[:-1], [rows[1], rows[0], *rows[2:]]):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                review.summarize(bad)

    def test_identical_missions_and_late_edit(self):
        for family, edited in product(run.FAMILIES, (False, True)):
            scores = {}
            for method in run.METHODS:
                p = dict(self.plan, family=family, edit=edited, method=method)
                scores[method] = review.score(self.graph, p, run.trial(self.graph, p))
            current, history, queue = (scores[m] for m in run.METHODS)
            self.assertTrue(current["delivered"])
            self.assertEqual(current["action_hash"], history["action_hash"])
            self.assertGreater(history["reprocessed"], current["reprocessed"])
            self.assertGreater(current["charges"], 0)
            self.assertEqual(bool(current["recovery_frame"]), edited)
            if edited:
                self.assertGreater(current["recovery_frame"], current["edit_frame"])
                self.assertTrue(queue["truthful"])
                self.assertFalse(queue["delivered"])
                self.assertGreater(queue["extra"], 0)
            else:
                self.assertEqual(queue["action_hash"], current["action_hash"])

    def test_no_future_entity_or_neighbour(self):
        for field, value in [("entities", [{"id":"unknown", "node":"31", "group":"blue"}]),
                             ("edges", {"1":14, "31":1})]:
            changed = deepcopy(self.record)
            changed["inputs"][0][field] = value
            with self.assertRaisesRegex(ValueError, "local_only"):
                review.score(self.graph, self.plan, changed)

    def test_recovery_and_effect_pairing(self):
        for path, value, error in [(("recovery", "query"), "invented", "sequence"),
                                   (("edit", "frame"), 1, "sequence"),
                                   (("receipts", 0, "event_id"), "invented", "effect"),
                                   (("receipts", 0, "command", "revision"), 1, "action"),
                                   (("reprocessed",), 1, "work")]:
            changed = deepcopy(self.record)
            d = changed
            for k in path[:-1]:
                d = d[k]
            d[path[-1]] = value
            with self.assertRaisesRegex(ValueError, error):
                review.score(self.graph, self.plan, changed)

    def test_unreported_prefix_fails(self):
        changed = deepcopy(self.record)
        first = next(r["command"]["entity"] for r in changed["receipts"] if r["command"]["entity"])
        del changed["report"]["items"][first]
        result = review.score(self.graph, self.plan, changed)
        self.assertFalse(result["truthful"])
        self.assertFalse(result["delivered"])

    def test_second_resolution_keeps_the_original_eight_orders(self):
        planned = fine.plans()
        self.assertEqual(len(planned), 8)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            fine.check(planned, [], {})
        with self.assertRaisesRegex(ValueError, "wrong_resolution"):
            fine.check(planned, [self.record]*8, {"E5":{"summary":{"tile_px":96}}})
        archive = json.loads((layouts.PUBLIC/"fine.json").read_bytes())
        self.assertEqual(archive["identity"]["fine"],
                         sha256(Path(fine.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest())
        rows = archive["orders"]
        self.assertEqual([r["trial"] for r in rows], [run.digest(p)[:20] for p in planned])
        self.assertEqual(sum(r["delivered"] for r in rows), 8)
        self.assertEqual(sum(r["actions"] for r in rows), 3574)
        self.assertEqual(sum(r["checked"] for r in rows), 694)
        self.assertTrue(all(r["recovery_frame"] and r["charges"] and not r["extra"] for r in rows))


class CompositeOrders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        graph = chain(16)
        graph["points"] = {k:[10+4*int(k), 10] for k in graph["edges"]}
        cls.world = composition.fixture(graph, "E5", lambda x,y: int(x < 15))

    def test_missing_cycle_and_unsupported_dependencies(self):
        chain_order = composition.constraints("甲", "normal")
        for dependencies in ({}, dict(chain_order, inspect=["extra"]), dict(chain_order, map=[]),
                             dict(chain_order, search=["inspect"]), dict(chain_order, inspect=["map", "map"])):
            with self.assertRaises(ValueError):
                composite.prerequisites(dependencies)
        self.assertEqual(composite.prerequisites(chain_order)["inspect"], ["arrive", "map", "search"])

    @staticmethod
    def mixed_station():
        items = [dict(id=k, node="0", role=role, group=k) for k,role in
                 (("desk","arrive"), ("sign","search"), ("meeting","inspect"), ("甲","map"))]
        view = dict(site="s", frame=0, here="0", edges={}, entities=items, energy=470, reserve=30, capacity=3200)
        order = dict(search=[], inspect=["search"], arrive=["inspect"], map=["arrive"])
        return view, order

    def test_single_family_cannot_take_over_before_first_action(self):
        view, order = self.mixed_station()
        with TemporaryDirectory() as d:
            path = Path(d)/"ledger.db"
            with Journal(path) as db:
                owner = composite.Session(db, "t", "tr", "b")
                owner.request("i", "start", site="s", area="甲", dependencies=order)
            with Journal(path) as db:
                old = continuation.Session(db, "t", "tr", "b")
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    old.request("foreign", "step", view=view)
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    old.read()
                self.assertEqual(len(db.events("t")), 1)
                owner = composite.Session(db, "t", "tr", "b")
                self.assertEqual(owner.request("d", "step", view=view)["kind"], "search")

    def test_cross_service_request_id_cannot_replay_or_settle(self):
        view, order = self.mixed_station()
        with TemporaryDirectory() as d:
            path = Path(d)/"ledger.db"
            with Journal(path) as db:
                owner = composite.Session(db, "t", "tr", "b")
                owner.request("i", "start", site="s", area="甲", dependencies=order)
                cmd = owner.request("d", "step", view=view)
                self.assertEqual(cmd["kind"], "search")
                prior = db.events("t")
            with Journal(path) as db:
                old = continuation.Session(db, "t", "tr", "b")
                with self.assertRaisesRegex(ValueError, "journal_request_conflict"):
                    old.request("d", "step", view=view)
                receipt = dict(command=cmd, frame=1, energy=470, position="0", value="sign",
                               event_id="e", status="applied", stopped=True)
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    old.request("a", "ack", witness=receipt)
                self.assertEqual(db.events("t"), prior)
                owner = composite.Session(db, "t", "tr", "b")
                self.assertEqual(owner.request("d", "step", view=view),
                                 dict(replayed=True, frame=0, pending="t/1", report=None))
                owner.request("a", "ack", witness=receipt)
                nxt = owner.request("e", "step", view=dict(view, frame=1))
                self.assertEqual((nxt["kind"], nxt["operation_id"]), ("inspect", "t/2"))
                self.assertEqual(len(db.events("t")), 4)

    def test_dependency_version_is_pinned_in_checkpoint_and_replay(self):
        view, order = self.mixed_station()
        with Journal(":memory:") as db:
            owner = composite.Session(db, "t", "tr", "b")
            owner.request("i", "start", site="s", area="甲", dependencies=order)
            owner.request("d", "step", view=view)
            state = db.load("t")
            self.assertEqual(state["version"], "trek.composite/"+composite.VERSION)
            self.assertEqual(state["continuation_version"], continuation.VERSION)
            before = db.events("t")
            for event in before:
                self.assertEqual(event["payload"]["provider"], "trek.composite")
                self.assertEqual(event["payload"]["continuation_version"], continuation.VERSION)
            with patch.object(continuation, "VERSION", "incompatible"):
                with self.assertRaisesRegex(ValueError, "binding"):
                    owner.read()
                with self.assertRaisesRegex(ValueError, "journal_request_conflict"):
                    owner.request("d", "step", view=view)
            self.assertEqual(owner.read()["pending"], "t/1")
            self.assertEqual(db.events("t"), before)

    def test_reject_single_family_and_unversioned_composite_identity(self):
        view, order = self.mixed_station()
        for legacy_composite in (False, True):
            with self.subTest(legacy_composite=legacy_composite), Journal(":memory:") as db:
                if legacy_composite:
                    # The old composite format used continuation's version as the checkpoint version.
                    state = continuation.start("t", "tr", "b", "先到前台，再为甲区建图，最后汇报当前位置。", "s")
                    state.update(composite_version="1.0.0", area="甲", requires=composite.prerequisites(order))
                    db.apply("t", "tr", "i", dict(kind="start", binding="b", version="1.0.0",
                             data=dict(site="s", area="甲", dependencies=order)), lambda _: (state, {}))
                else:
                    old = continuation.Session(db, "t", "tr", "b")
                    old.request("i", "start", site="s", text="先到前台，再为甲区建图，最后汇报当前位置。")
                    old.request("d", "step", view=view)
                before = db.events("t")
                new = composite.Session(db, "t", "tr", "b")
                with self.assertRaisesRegex(ValueError, "binding"):
                    new.read()
                with self.assertRaisesRegex(ValueError, "binding"):
                    new.request("foreign", "step", view=view)
                with self.assertRaisesRegex(ValueError, "journal_request_conflict"):
                    if legacy_composite:
                        new.request("i", "start", site="s", area="甲", dependencies=order)
                    else:
                        new.request("d", "step", view=view)
                self.assertEqual(db.events("t"), before)

    def test_pending_blocks_steps_and_draining_allows_only_reconciliation(self):
        with Journal(":memory:") as db:
            session = composite.Session(db, "t", "t-trace", "station-1")
            session.request("i", "start", site=self.world["site"], area="乙",
                            dependencies=composition.constraints("乙", "normal"))
            station = run.Station(self.world, "t")
            view = composition.local(station)
            cmd = session.request("d", "step", view=view)
            station.accept(cmd, 0)
            original = station.effect()
            self.assertEqual(session.request("d", "step", view=view)["pending"], cmd["operation_id"])
            with self.assertRaisesRegex(ValueError, "not_idle"):
                session.request("d2", "step", view=view)
            wrong = deepcopy(original)
            wrong["command"]["frame"] = False
            with self.assertRaisesRegex(ValueError, "unbound_effect"):
                session.request("bad", "ack", witness=wrong)
            session.draining = True
            with self.assertRaisesRegex(ValueError, "draining"):
                session.request("d3", "step", view=view)
            self.assertEqual(session.request("a", "ack", witness=original)["frame"], 1)
            self.assertTrue(session.request("a", "ack", witness=original)["replayed"])
            with self.assertRaisesRegex(ValueError, "binding"):
                composite.Session(db, "t", "other", "station-1").read()
            self.assertEqual(len(db.events("t")), 3)

    def test_invalid_map_sample_never_unlocks_following_stage(self):
        with Journal(":memory:") as db:
            session = composite.Session(db, "t", "t-trace", "station-1")
            session.request("i", "start", site=self.world["site"], area="乙",
                            dependencies=composition.constraints("乙", "normal"))
            station = run.Station(self.world, "t")
            for i in range(100):
                cmd = session.request(f"d{i}", "step", view=composition.local(station))
                station.accept(cmd, 0)
                receipt = station.effect()
                if cmd["kind"] == "map":
                    broken = deepcopy(receipt)
                    broken["value"]["cells"][0][0] = 100
                    with self.assertRaisesRegex(ValueError, "map_evidence"):
                        session.request("bad", "ack", witness=broken)
                    self.assertEqual(session.read()["pending"], cmd["operation_id"])
                    with self.assertRaisesRegex(ValueError, "not_idle"):
                        session.request("early", "step", view=composition.local(station))
                    session.request("reconcile", "ack", witness=receipt)
                    self.assertIsNone(session.read()["pending"])
                    return
                session.request(f"a{i}", "ack", witness=receipt)
        self.fail("no map operation")

    def test_one_ledger_recovery_and_missing_witness(self):
        with TemporaryDirectory() as folder:
            for arm in ("restart", "unknown"):
                p = dict(building="E5", area="甲", arm=arm)
                row = composition.trial(self.world, p, folder)
                result = compound_review.score(self.world, p, row)
                self.assertEqual(result["map_effects"], 1)
                self.assertEqual(result["delivered"], int(arm == "restart"))
                self.assertEqual(result["blocked"], int(arm == "unknown"))
                row["lookup"]["operation"] = "other"
                with self.assertRaisesRegex(ValueError, "query"):
                    compound_review.score(self.world, p, row)

    def test_published_composite_panel(self):
        evidence = json.loads((layouts.PUBLIC/"compound.json").read_bytes())
        for key, value in evidence["identity"]["composite"].items():
            self.assertEqual(sha256((layouts.ROOT/key).read_bytes().replace(b"\r\n", b"\n")).hexdigest(), value)
        groups = compound_review.summarize(evidence["orders"])
        self.assertEqual(groups, evidence["totals"])
        self.assertEqual(groups["restart"]["same_as_normal"], 8)
        self.assertEqual(groups["unknown"]["blocked"], 8)
        self.assertEqual(groups["ungated"]["complete_set"], 8)
        self.assertEqual(groups["ungated"]["delivered"], 0)
        with self.assertRaisesRegex(ValueError, "unpaired"):
            compound_review.summarize(evidence["orders"][:-1])


if __name__ == "__main__":
    unittest.main()
