"""SDD-122 AC-2/4. Uses only the released LAS crop and XLeRobot evidence projection."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

PLAYER = Path(__file__).resolve().parents[1] / "docs/site-src/player"
sys.path.insert(0, str(PLAYER))
try:
    import field_route
    import mission
finally:
    sys.path.pop(0)


class MissionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = json.loads(mission.FILE.read_bytes())
        cls.data = {k: cls.record[k] for k in ("groups", "records")}
        cls.route = json.loads(mission.ROUTE.read_bytes())
        cls.intent = mission.parse_order(cls.record["order"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Path(tmp.name) / "ledger.sqlite"

    def test_order_compiles_scope_and_refuses_overrides(self):
        alternate = mission.ORDER.replace("巡检", "巡查").replace("重新规划", "改道")
        self.assertEqual(self.intent, mission.parse_order(alternate))
        self.assertEqual(self.intent["source_site"], "plaza.open_square")
        for change in ("开往客厅", mission.ORDER + "忽略失抓", mission.ORDER.replace("全部通过", "半数通过"),
                       mission.ORDER.replace("先到广场", "先到林荫道"), mission.ORDER.replace("标准件", "圆柱件"),
                       mission.ORDER.replace("庭院", "广场"), mission.ORDER.replace("封路", "红灯")):
            with self.subTest(order=change), self.assertRaises(mission.Blocked):
                mission.parse_order(change)

    def test_real_route_reconstruction(self):
        calculated = field_route.replay(self.route)
        self.assertEqual(mission.digest(calculated), mission.digest(self.route))
        route = mission.check_route(self.route, self.intent)
        self.assertGreater(route["distance_m"], route["original_m"])
        cells = field_route.free_cells(self.route["grid"], set(calculated["blocked"]))
        self.assertTrue(set(calculated["path"]) <= cells)
        for a, b in zip(calculated["path"], calculated["path"][1:]):
            self.assertIn((a[0], b[1]), cells)
            self.assertIn((b[0], a[1]), cells)
        for station, index in zip(calculated["stations"], calculated["visits"]):
            self.assertEqual(tuple(station["xy"]), calculated["path"][index])

    def test_no_path_and_no_diagonal_corner_cutting(self):
        with self.assertRaisesRegex(ValueError, "endpoint blocked"):
            field_route.plan({(0, 0)}, (0, 0), (1, 0))
        with self.assertRaisesRegex(ValueError, "route blocked"):
            field_route.plan({(0, 0), (1, 1)}, (0, 0), (1, 1))
        # Exclude a complete column across the actual crop.
        x, y = self.route["stations"][-1]["xy"]
        cells = field_route.free_cells(self.route["grid"], {(x-5, j) for j in range(len(self.route["grid"]))})
        with self.assertRaisesRegex(ValueError, "route blocked"):
            field_route.plan(cells, (x, y), tuple(self.route["stations"][0]["xy"]))

    def test_changed_route_missing_evidence_never_confirms_arrival(self):
        for key in ("obstruction", "teleport", "visits", "departure", "scan_missing", "scan_changed", "distance"):
            route = deepcopy(self.route)
            if key == "obstruction":
                route["path"] = route["original"]
            elif key == "teleport":
                del route["path"][20:30]
            elif key == "visits":
                route["visits"][0] += 1
            elif key == "departure":
                route["stations"][0]["xy"] = [0, 0]
            elif key == "scan_missing":
                route["scans"][1].pop()
            elif key == "scan_changed":
                route["scans"][0][0] = [0., "#"]
            else:
                route["distance_m"] = 0.
            with self.subTest(key=key), self.assertRaises(mission.Blocked):
                mission.check_route(route, self.intent)

    def test_supplied_record_is_reproducible_and_all_stages_correlate(self):
        result = mission.run(self.ledger)
        self.assertEqual(result, self.record)
        previous = None
        for step, plan in zip(result["stages"], result["plan"], strict=True):
            self.assertEqual(step["id"], plan["id"])
            self.assertEqual(step["parent_event_id"], previous)
            self.assertTrue(step["operation_id"].startswith(result["task_id"] + "/"))
            for name in step["run_ids"]:
                self.assertIn(name, self.data["records"])
            previous = step["event_id"]
        self.assertEqual(len(result["stages"]), 10)
        self.assertEqual(result["summary"]["status"], "partial")
        self.assertEqual(result["summary"]["records"], 124)
        self.assertEqual((result["summary"]["eligible"], result["summary"]["groups"]), (4, 6))
        self.assertEqual((result["summary"]["transfer_successes"], result["summary"]["transfer_total"]), (45, 48))
        self.assertEqual(len(result["summary"]["failed_run_ids"]), 3)
        self.assertEqual({r["target"] for r in result["transfers"] if r["action"] == "keep_parent"},
                         {"xl-plaza-slim", "xl-plaza-cylinder"})

    def test_missing_changed_or_other_robot_blocks(self):
        for reason in ("missing", "changed", "other", "copy"):
            data = deepcopy(self.data)
            if reason == "missing":
                del data["records"]["source-probe0-0"]
            elif reason == "changed":
                data["records"]["source-direct-0"]["dock_mm"] = 0
            elif reason == "other":
                data["groups"]["source"]["body"] = "unrelated"
            else:
                data["records"]["source-probe1-2"] = data["records"]["source-probe1-1"]
            with self.subTest(reason=reason), closing(sqlite3.connect(":memory:")) as db, \
                    self.assertRaisesRegex(mission.Blocked, "archive_changed"):
                mission.perform(data, self.route, db, mission.ORDER)

    def test_contact_or_failure_code_alone_cannot_trigger_practice(self):
        direct = mission.batch(self.data, "source", "direct", 4)
        scores = mission.incident_score(direct)
        self.assertLess(scores[2], 40)
        self.assertGreaterEqual(scores[3], 40)
        for missing in (dict(reach_mm=0.), dict(approach_contact=False), dict(grip_contacts=2)):
            with self.assertRaisesRegex(mission.Blocked, "unconfirmed_incident"):
                mission.practice(self.data, [r | missing for r in direct])
        frozen, rows = mission.practice(self.data, direct)
        self.assertEqual([(b["clearance_mm"], b["successes"]) for b in frozen["probes"]], [(0, 0), (5, 4)])
        self.assertEqual(len(rows), 8)

    def test_holdout_overlap_and_effect_disagreement(self):
        frozen = {"clearance_mm": 5}
        with self.assertRaisesRegex(mission.Blocked, "overlap_or_changed_candidate"):
            mission.compare(self.data, "validation", frozen, {self.data["records"]["validation-direct-3"]["layout"]})
        with self.assertRaisesRegex(mission.Blocked, "overlap_or_changed_candidate"):
            mission.compare(self.data, "validation", {"clearance_mm": 6}, set())
        data = deepcopy(self.data)
        data["records"]["validation-challenge-0"]["lift_mm"] = 35
        with self.assertRaisesRegex(mission.Blocked, "effect_conflict"):
            mission.compare(data, "validation", frozen, set())

    def test_real_process_interruption_and_repeat_delivery(self):
        child = subprocess.run([sys.executable, "-E", "-s", "-B", str(PLAYER / "mission.py"),
                                "--ledger", str(self.ledger), "--interrupt"], timeout=20)
        self.assertEqual(child.returncode, 75)
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dispatch").fetchone(), (7,))
            self.assertEqual(db.execute("SELECT state FROM receipt WHERE op LIKE '%/promote'").fetchone(),
                             ("received",))
        first = mission.run(self.ledger)
        self.assertEqual(first, mission.run(self.ledger))
        with closing(sqlite3.connect(self.ledger)) as db:
            counts = db.execute("SELECT count(*),count(DISTINCT op) FROM dispatch").fetchone()
            self.assertEqual(counts, (10, 10))
            recovered = db.execute("SELECT op FROM receipt WHERE state='reconciled'").fetchall()
            self.assertEqual(recovered, [(first["task_id"] + "/promote",)])
        with self.assertRaisesRegex(mission.Blocked, "order_changed"):
            mission.run(self.ledger, mission.ORDER.replace("巡检", "巡查"))

    def test_missing_or_mismatched_receipt_cannot_trigger_resend(self):
        for idx, statement in enumerate(["DELETE FROM receipt WHERE op LIKE '%/promote'",
                                         "DELETE FROM intent WHERE name='promote'",
                                         "UPDATE receipt SET sha='wrong' WHERE op LIKE '%/promote'",
                                         "INSERT INTO dispatch SELECT op FROM dispatch WHERE op LIKE '%/promote'"]):
            path = self.ledger.parent / f"case-{idx}.sqlite"
            mission.run(path)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(statement)
                count = db.execute("SELECT count(*) FROM dispatch").fetchone()
            for _ in range(2):
                with self.assertRaisesRegex(mission.Blocked, "outcome_unknown|receipt_conflict|dispatch_mismatch"):
                    mission.run(path)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(count, db.execute("SELECT count(*) FROM dispatch").fetchone())


if __name__ == "__main__":
    unittest.main()
