"""SDD-166. Offline evidence tests, binding and negative controls."""
from __future__ import annotations

from copy import deepcopy
import gzip
import json
from pathlib import Path
import unittest

from edge_contracts.open_floor import parse_edit, parse_order
from tests import test_sdd160_e1 as fixture
from tests.system.tro_language import study

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "artifacts/verification/tro-language/study01"


class LanguagePanel(unittest.TestCase):
    def test_partitions_and_legal_extensions(self):
        seen = set()
        for split, n in (("dev", 6), ("holdout", 9)):
            panel = study.cases(split)
            for port in study.PORTS:
                rows = [c for c in panel if c["port"] == port]
                self.assertEqual(study.Counter(c["decision"] for c in rows),
                                 dict(accept=2*n, clarify=n, reject=n))
                for case in rows:
                    self.assertNotIn(case["utterance"], seen)
                    seen.add(case["utterance"])
                    if port == "sequence" and case["decision"] == "accept":
                        self.assertTrue(study.legal(case["expected"]))
        self.assertEqual(len(seen), 180)
        self.assertEqual(study.legal({"before": ["NM", "NR"]}), ["NMR", "NRM"])
        self.assertEqual(study.legal({"before": ["NM", "MR", "RN"]}), [])

    def test_partial_clauses_and_context_are_not_implicit_grants(self):
        for edit in ("东区禁止通行。", "跳过西区的办公室。", "把东区重新加进来，再开门。",
                     "现在进度怎么样了？可以进屋吗？", "先跳过东区或西区"):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                parse_edit(edit, category="会议室")
        self.assertEqual(parse_edit("跳过东区", category="会议室"), dict(kind="exclude", zone="东区"))
        self.assertEqual(parse_edit("优先检查西区", category="会议室"), dict(kind="prioritize", zone="西区"))
        order = study.cases("dev")[0]
        self.assertEqual(parse_order(order["utterance"]), order["expected"])
        for term in ("所有", "只在门口观察", "或看不清", "待复核", "继续检查", "汇报结果"):
            with self.subTest(term=term), self.assertRaises(ValueError):
                parse_order(order["utterance"].replace(term, ""))

    def test_tamper_and_illegal_dispatch(self):
        doc = json.loads(gzip.decompress((ARCHIVE / "dev-after.json.gz").read_bytes()))
        panel = study.cases("dev")
        case = next(c for c in panel if c["port"] == "sequence" and c["decision"] == "accept")
        row = doc["rows"][panel.index(case)]
        self.assertEqual(study.grade(case, row)["exact"], 1)
        other = deepcopy(row)
        other["steps"].reverse()
        self.assertEqual(study.grade(case, other)["exact"], 0)
        other["text"] += "。"
        with self.assertRaises(ValueError):
            study.grade(case, other)
        trial = deepcopy(doc["loop"][1])
        self.assertEqual(study.loop_grade(case, row, trial)["passed"], 1)
        trial["task"]["steps"][1]["operation_id"] = "unauthorized"
        self.assertEqual(study.loop_grade(case, row, trial)["passed"], 0)

    def test_stored_record_matches_independent_rescore(self):
        expected = json.loads((ROOT / "docs/evidence/tro-language/summary.json").read_bytes())
        self.assertEqual({s: study.summarize(ARCHIVE, s) for s in study.LOCKS}, expected)


class PartialOrder(unittest.TestCase):
    setUp = fixture.SpokenOrders.setUp
    plan = fixture.SpokenOrders.plan

    def test_resolve_dependencies_before_binding_a_serial_plan(self):
        text = "去质检站、汇报经纬度、扫描甲区并建图，只要求建图先于导航。"
        provider, steps = self.plan(text)
        self.assertEqual(provider, "local/composite@1.2.0")
        self.assertEqual(study.decode(steps), ("RMN", dict(R="WGS84", M="甲区", N="质检站")))
        self.assertEqual([s.get("skill", {}).get("id") for s in steps],
                         [None, "autonomous_exploration", "semantic_navigation"])
        self.caps[fixture.NAV]["draining"] = True
        with self.assertRaises(fixture.Refused):
            self.plan(text)

    def test_incomplete_and_contradictory_partial_requests(self):
        for request in ("去门岗、汇报经纬度、给大厅建图，只要求建图先于建图",
                        "去门岗、汇报经纬度、给大厅建图，只要求建图先于汇报，之后开门",
                        "去门岗、汇报经纬度、给大厅建图，三项顺序不限，禁止去门岗",
                        "去门岗、去仓库、给大厅建图，三项顺序不限",
                        "去门岗和测量、汇报经纬度、给大厅建图，三项顺序不限",
                        "去门岗、汇报经纬度、给那里建图，三项顺序不限",
                        "去门岗、汇报经纬度、给大厅建图，三项顺序不限？"):
            with self.subTest(request=request), self.assertRaises(fixture.Refused):
                self.plan(request)


if __name__ == "__main__":
    unittest.main()
