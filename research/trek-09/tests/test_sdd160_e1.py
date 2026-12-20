"""SDD-160 AC-1. Additional utterances and ambiguity controls, no model or actuator."""
import itertools
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent import planning
from edge_contracts.errors import Refused
from tests import test_sdd151_language as fixture
from tests.test_skill_workflows import _survey_nav_caps


NAV, MAP = "navigate_survey_place", "survey_area"
SKILLS = Path(__file__).resolve().parents[1] / "plugins" / "skills"


class SpokenOrders(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, EDGE_SKILL_WORKFLOWS="1", EDGE_SKILL_DIR=str(SKILLS))
        env.start()
        self.addCleanup(env.stop)
        self.caps = _survey_nav_caps()

    def plan(self, text, **kw):
        with patch.object(planning, "model_proposal", side_effect=AssertionError("unexpected inference")):
            return planning.plan(text, self.caps, use_skills=True, **kw)

    def test_each_order_preserves_frame_and_distinct_skill_bindings(self):
        clauses = {
            "前往地库北出口": (NAV, {"place": "地库北出口"}, "semantic_navigation"),
            "扫描乙区连廊并建图": (MAP, {"area": "乙区连廊"}, "autonomous_exploration"),
            "汇报经纬度": ("status", {}, None),
        }
        for order in itertools.permutations(clauses):
            with self.subTest(order=order):
                provider, steps = self.plan("先" + "，然后".join(order))
                self.assertEqual(provider, "local/composite@1.0.0" if order == tuple(clauses)
                                 else "local/composite@1.1.0")
                self.assertEqual(len(steps), 3)
                for text, step in zip(order, steps):
                    tool, args, skill = clauses[text]
                    self.assertEqual((step["tool"], step["args"]), (tool, args))
                    self.assertEqual(step.get("skill", {}).get("id"), skill)
                    self.assertEqual(step.get("status_frame"), "WGS84" if tool == "status" else None)
                    self.assertEqual(step["binding"], planning.binding(self.caps[tool]))

    def test_new_development_paraphrases(self):
        for text, expected in (
            ("目的地设为访客通道，出发", [(NAV, {"place": "访客通道"})]),
            ("麻烦把仓储东区的图建起来，接下来跑一趟门卫", [(MAP, {"area": "仓储东区"}), (NAV, {"place": "门卫"})]),
            ("赶到 A-8 门厅，接着给展区建一张地图", [(NAV, {"place": "A-8 门厅"}), (MAP, {"area": "展区"})]),
            ("请先跟我说一下状态，随后到卸货台", [("status", {}), (NAV, {"place": "卸货台"})]),
            ("样品库先走一趟，随后帮我把西厅测绘成图", [(NAV, {"place": "样品库"}), (MAP, {"area": "西厅"})]),
        ):
            with self.subTest(text=text):
                _, steps = self.plan(text)
                self.assertEqual([(s["tool"], s["args"]) for s in steps], expected)

    def test_report_before_travel_and_spoken_coordinates(self):
        for text in ("先汇报经纬度，接着开到动力间", "把当前纬度和经度报给我", "去接驳点再把当前经纬度告诉我"):
            with self.subTest(text=text):
                _, steps = self.plan(text)
                self.assertEqual([s.get("status_frame") for s in steps if s["tool"] == "status"], ["WGS84"])

    def test_no_partial_plan_or_unknown_effects(self):
        for text in ("先去配电室，再把工具递给老师傅", "去门岗后把钥匙放在桌上", "去大厅把氧气瓶拿来",
                     "前往后门，别进入值班区", "到候车厅，等十秒再把现场地图扫出来",
                     "如果无人，先去老楼再给大厅建图", "把西区的图扫出来，再去那里",
                     "先到门岗，等待确认后为宿舍建图", "去甲区或乙区", "先给甲区和乙区建图，最后回到门卫",
                     "扫描研发区并建图，最后去食堂？", "先别去工具室", "禁止把停车场测绘成图",
                     "去北楼打个转，再为资料室建图", "先扫描车间并建图，然后去东门，然后去西门",
                     "先到东区，再把手里的纸条交给同事", "先到大门，接下来请打开阀门"):
            with self.subTest(text=text), self.assertRaises(Refused):
                self.plan(text)

    def test_arrival_requires_navigation_and_unsupported_effects_never_become_places(self):
        for text in ("先建图，到那儿再报告状态", "扫描大厅并建图，到达后汇报状态",
                     "前往大门，接着为甲区建图，到那儿再汇报状态",
                     "先查询状态，到了以后再为内院建图", "去前台取快递", "开到北门等十分钟"):
            with self.subTest(text=text), self.assertRaises(Refused):
                self.plan(text)

    def test_unavailable_dependencies_and_direct_grant_cannot_extend_plan(self):
        order = "扫描报告厅并建图，然后去值班室"
        proposal = planning.skill_workflows.match_direct_request("去值班室", self.caps)
        with self.assertRaises(Refused):
            self.plan(order, direct_match=proposal)
        for tool in NAV, MAP:
            for change in ({"draining": True}, {"status": "offline"}, {"effect": "read"}):
                with self.subTest(tool=tool, change=change), patch.dict(self.caps[tool], change):
                    with self.assertRaises(Refused):
                        self.plan(order)
            with tempfile.TemporaryDirectory() as directory:
                name = "semantic-navigation.skill.json" if tool == NAV else "autonomous-exploration.skill.json"
                (Path(directory) / name).write_bytes((SKILLS / name).read_bytes())
                with patch.dict(os.environ, EDGE_SKILL_DIR=directory), self.assertRaises(Refused):
                    self.plan(order)


class GeographicDispatch(unittest.TestCase):
    """Loopback worker and real status dispatch. A local pose cannot stand in for a fix."""
    api = fixture.CompositeDispatch.api
    wait = fixture.CompositeDispatch.wait
    terminal = fixture.CompositeDispatch.terminal
    model = fixture.CompositeDispatch.model
    verify = fixture.CompositeDispatch.verify

    def setUp(self):
        self.robot = fixture.fixture.service.HttpCoreRobot("http://unused")
        self.fix = dict(frame="WGS84", latitude=31.2, longitude=121.4, age_s=.3, fresh=True,
                        source="fixture", fix_quality=4)
        self.robot.geographic_position = lambda: dict(self.fix)
        self.robot.odometry = lambda: self.fail("unexpected odometry read")
        fixture.CompositeDispatch.setUp(self)
        self.approval.set()

    def run_tool(self, step, op, cap, trace, context):
        if step["tool"] == "status":
            self.calls.append((op, "status", step.get("status_frame")))
            return self.robot.run(step, op, cap, trace, context)
        return fixture.CompositeDispatch.run_tool(self, step, op, cap, trace, context)

    def test_worker_keeps_frame_and_checks_freshness_before_travel(self):
        order = "先扫描门厅并建图，接着报告GPS坐标，然后去仓库后门"
        self.api("tasks", id="trip", text=order)
        task = self.terminal("SUCCEEDED")
        self.assertEqual([call[1] for call in self.calls], [MAP, "status", NAV])
        self.assertEqual(self.calls[1][2], "WGS84")
        self.assertEqual(task["steps"][1]["status_frame"], "WGS84")
        self.fix["fresh"] = False
        self.api("tasks", id="next", text=order)
        task = self.terminal("BLOCKED", "next")
        self.assertEqual([call[1] for call in self.calls[3:]], [MAP, "status"])
        self.assertNotIn("operation_id", task["steps"][2])
        self.assertEqual(self.models, [])
