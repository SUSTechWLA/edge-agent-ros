"""SDD-151. Real planner, loopback Agent and workers. No model, ROS or hardware."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests import test_sdd138_interrupt as fixture
from tests.test_skill_workflows import _survey_nav_caps
import planning
import skill_workflows


NAV = "navigate_survey_place"
SURVEY = "survey_area"
ORDER = "前往前台，然后扫描会议室并建图"


class CompositeLanguage(unittest.TestCase):
    def setUp(self):
        config = patch.dict(os.environ, {
            "EDGE_SKILL_WORKFLOWS": "1", "EDGE_SKILL_DIR": str(ROOT / "plugins" / "skills"),
        })
        config.start()
        self.addCleanup(config.stop)
        self.caps = _survey_nav_caps()

    def plan(self, text, **kwargs):
        return planning.plan(text, self.caps, use_skills=True,
                             model_request=lambda *_: self.fail("unexpected model request"), **kwargs)

    def test_named_actions_keep_order_versions_and_each_skill(self):
        for text in [ORDER + "，最后报告状态", "请先去前台，接着为会议室自主建图，然后查询状态",
                     "先到前台再探索会议室并建图，随后汇报状态。"]:
            with self.subTest(text=text):
                events = []
                provider, steps = self.plan(text, trace=lambda name, row: events.append((name, row)))
                self.assertEqual(provider, "local/composite@1.0.0")
                self.assertEqual([(s["tool"], s["args"]) for s in steps], [
                    (NAV, {"place": "前台"}), (SURVEY, {"area": "会议室"}), ("status", {})])
                for s in steps:
                    self.assertEqual(s["binding"], planning.binding(self.caps[s["tool"]]))
                    self.assertEqual(s["version"], self.caps[s["tool"]]["version"])
                    self.assertEqual(s["status"], "PENDING")
                    self.assertIn("verification", s)
                self.assertEqual([s["skill"]["id"] for s in steps[:2]],
                                 ["semantic_navigation", "autonomous_exploration"])
                self.assertNotIn("skill", steps[2])
                self.assertEqual([r["skill_digest"] for n, r in events if n == "planner.skill_selected"],
                                 [s["skill"]["digest"] for s in steps[:2]])

    def test_missing_scope_and_time_refuse_before_dispatch(self):
        for text in ["前往前台，然后建图", "前往前台并建图", "去前台，然后自主建图",
                     "前往前台，等三分钟再回来", "先去前台然后开灯", "去前台，再等一下",
                     "去前台，然后扫描那里并建图", "前往前台，然后扫描A或B并建图",
                     "前往前台，然后扫描并建图", ORDER + "，然后开门", "go to lobby then wait 3 minutes"]:
            with self.subTest(text=text):
                with self.assertRaises(planning.Refused) as ctx:
                    self.plan(text)
                self.assertEqual(getattr(ctx.exception, "code", None), "planner.composite_clarify")

    def test_no_conditional_negative_or_query_motion(self):
        for text in ["去前台，如果有人就去仓库，否则回到车间", "去前台，若有人就去仓库",
                     "去前台，再去车间，不要经过仓库", "前往前台，先别建图",
                     "先去前台，然后不要扫描仓库并建图", "前往前台，等我确认后再扫描前厅并建图",
                     ORDER+"？"]:
            with self.subTest(text=text), self.assertRaises(planning.Refused):
                self.plan(text)

    def test_remnants_and_ambiguous_places_cannot_become_parameters(self):
        for text in ["去前台，开灯", "前往前台，然后去车间并开门", "去前台，再去仓库然后报告状态并开灯",
                     "先去前台，扫描A和B并建图", "去前台，然后探索车间与仓库并建图",
                     "从南门出发，去前台，然后建图", "前往大厅，等几分钟再返回",
                     "去前台，然后扫描会议室并开灯并建图", "去前台，再去仓库，等我再回来",
                     "前往大厅，等待后再返回", "去前台，关上窗户", "前往前台，然后报告状态，再去仓库"]:
            with self.subTest(text=text), self.assertRaises(planning.Refused):
                self.plan(text)

    def test_coordinate_reports_never_lose_their_frame(self):
        for text in ["前往前台，到了以后汇报GPS坐标", ORDER + "，最后报告当前经纬度",
                     "去前台，扫描会议室并建图，随后查询GPS坐标"]:
            with self.subTest(text=text):
                steps = self.plan(text)[1]
                self.assertEqual(steps[-1]["tool"], "status")
                self.assertEqual(steps[-1]["status_frame"], "WGS84")

    def test_original_routes_and_status(self):
        for text in ["先去1号充电桩，再去2号消防栓", "先去前台，然后去仓库，再返回前台",
                     "前往教学楼门外北侧等候点", "前往北纬31.2801, 东经121.5002", "前往并州路", "去车间，再回前台"]:
            with self.subTest(text=text):
                provider, steps = self.plan(text)
                self.assertTrue(provider.startswith("skill/semantic_navigation@"))
                self.assertEqual([s["tool"] for s in steps], [NAV])
        self.assertEqual([s["tool"] for s in self.plan("去大厅，到了以后报告状态")[1]], [NAV, "status"])
        self.assertEqual(self.plan("扫描会议室并建图")[1][0]["args"], {"area": "会议室"})

    def test_status_after_one_or_two_visits_is_not_part_of_a_name(self):
        for text, place in [("前往前台然后报告状态", "前台"), ("去前台，随后报告位置", "前台"),
                            ("去前台，最后查询状态", "前台"), ("前往前台，报告状态", "前台"),
                            ("先去1号充电桩，再去2号消防栓，最后报告状态", "1号充电桩,再去2号消防栓")]:
            with self.subTest(text=text):
                provider, steps = self.plan(text)
                self.assertEqual(provider, "local")
                self.assertEqual([(s["tool"], s["args"]) for s in steps],
                                 [(NAV, {"place": place}), ("status", {})])
        del self.caps["status"]
        with self.assertRaises(planning.Refused):
            self.plan("去前台，随后报告位置")

    def test_missing_changed_or_draining_capability(self):
        for name, change in [(NAV, None), (SURVEY, None), ("status", None), (NAV, {"draining": True}),
                             (SURVEY, {"status": "offline"}), (SURVEY, {"effect": "read"}),
                             ("status", {"effect": "idempotent"})]:
            self.caps = _survey_nav_caps()
            if change is None:
                del self.caps[name]
            else:
                self.caps[name].update(change)
            with self.subTest(name=name, change=change), self.assertRaises(planning.Refused):
                self.plan(ORDER + "，最后报告状态")

    def test_kill_switch_and_missing_skill_never_admit_nav_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            for changes in [{"EDGE_SKILL_DIR": tmp}, {"EDGE_SKILL_WORKFLOWS": "0"}]:
                with self.subTest(changes=changes), patch.dict(os.environ, changes), self.assertRaises(planning.Refused):
                    self.plan(ORDER)

    def test_no_station_direct_escalation(self):
        proposal = skill_workflows.match_direct_request("前往前台", self.caps)
        with self.assertRaises(planning.Refused):
            self.plan(ORDER, direct_match=proposal)

    def test_ambiguous_skill_does_not_issue_a_navigation_prefix(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EDGE_SKILL_DIR": tmp}):
            for name in ("semantic-navigation.skill.json", "autonomous-exploration.skill.json"):
                (Path(tmp) / name).write_bytes((ROOT / "plugins/skills" / name).read_bytes())
            self.assertEqual(len(self.plan(ORDER)[1]), 2)
            conflict = json.loads((Path(tmp) / "autonomous-exploration.skill.json").read_bytes())
            conflict["id"] = "other_survey"
            (Path(tmp) / "other.skill.json").write_text(json.dumps(conflict), encoding="utf-8")
            with self.assertRaises(planning.Refused):
                self.plan(ORDER)


class CompositeDispatch(unittest.TestCase):
    api = fixture.Interrupted.api
    wait = fixture.Interrupted.wait
    terminal = fixture.Interrupted.terminal
    model = fixture.Interrupted.model

    def setUp(self):
        env = patch.dict(os.environ, {
            "EDGE_SKILL_WORKFLOWS": "1", "EDGE_SKILL_DIR": str(ROOT / "plugins" / "skills"),
        })
        env.start()
        self.addCleanup(env.stop)
        fixture.Interrupted.setUp(self)
        self.caps.update(_survey_nav_caps())
        fixture.service.runtime_plugins.load_policy.return_value["tools"] = {
            NAV: ["verify.ready"], SURVEY: ["verify.ready"],
        }
        self.reject = None

    def run_tool(self, step, op, cap, trace, context):
        self.calls.append((op, step["tool"], step["args"]))
        return {"operation": op, "source": "fixture"}

    def verify(self, pin, request, trace):
        op = request["operation_id"]
        self.checks.append(op)
        if not self.approval.wait(8):
            raise TimeoutError()
        return {"verdict": "fail" if request["tool"] == self.reject else "pass",
                "evidence": {"operation": op}}

    def start(self, task="trip"):
        self.approval.clear()
        self.api("tasks", id=task, text=ORDER + "，最后报告状态")
        op = task + "/step/1"
        self.wait(lambda: op in self.checks)
        self.assertEqual(self.calls[-1], (op, NAV, {"place": "前台"}))
        self.assertEqual(self.journal.get(task)["steps"][0]["status"], "VERIFYING")

    def test_dispatch_only_after_verification_in_same_ledger(self):
        self.start()
        self.approval.set()
        done = self.terminal("SUCCEEDED")
        self.assertEqual(self.checks, ["trip/step/1", "trip/step/2"])
        self.assertEqual(self.calls[1:], [("trip/step/2", SURVEY, {"area": "会议室"}),
                                         ("trip/step/3", "status", {})])
        kinds = [e["kind"] for e in done["events"] if e["kind"] in ("dispatch", "verification_passed")]
        self.assertEqual(kinds, ["dispatch", "verification_passed"] * 2 + ["dispatch"])
        self.assertEqual(done["llm_calls"], 0)

    def test_no_report_when_map_verification_fails(self):
        self.reject = SURVEY
        self.start()
        self.approval.set()
        done = self.terminal("BLOCKED")
        self.assertEqual([t for _, t, _ in self.calls], [NAV, SURVEY])
        self.assertNotIn("operation_id", done["steps"][2])

    def test_missing_area_does_not_issue_even_the_navigation(self):
        self.api("tasks", id="trip", text="前往前台，然后建图")
        done = self.terminal("BLOCKED")
        self.assertFalse(done["steps"])
        self.assertEqual(self.calls, [])

    def test_late_draining_blocks_pending_action_only(self):
        for i, change in enumerate(({"draining": True}, {"status": "draining"}, {"status": "offline"},
                                    {"status": "unavailable"})):
            with self.subTest(change=change):
                name = "trip" if i == 0 else "trip-" + str(i)
                self.caps[SURVEY] = _survey_nav_caps()[SURVEY]
                self.start(name)
                self.caps[SURVEY].update(change)
                self.approval.set()
                self.wait(lambda: self.journal.get(name)["state"] in ("BLOCKED", "SUCCEEDED"))
                task = self.journal.get(name)
                self.assertEqual(task["state"], "BLOCKED")
                self.assertEqual(task["steps"][0]["status"], "SUCCEEDED")
                self.assertNotIn("operation_id", task["steps"][1])
        self.api("tasks", id="other", text="报告状态")
        self.terminal("SUCCEEDED", "other")
        self.assertEqual([tool for _, tool, _ in self.calls], [NAV] * 4 + ["status"])


if __name__ == "__main__":
    unittest.main()
