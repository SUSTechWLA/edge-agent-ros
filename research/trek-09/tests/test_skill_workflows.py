"""SDD-074 AC-1..AC-3: Declarative Skill Workflows (0-LLM fast path + atomic tool preservation + LLM fallback)."""
import json
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

import planning  # noqa: E402
import skill_workflows  # noqa: E402
from edge_contracts import skill_workflow as contract  # noqa: E402


def _make_cap(tool_id, *, effect="read", params=None, endpoint=None, utterances=None, outcomes=None, physical=None):
    cap = {
        "id": tool_id,
        "version": "1.0.0",
        "description": tool_id,
        "effect": effect,
        "parameters": dict(params or {}),
    }
    if endpoint:
        cap["endpoint"] = endpoint
    if utterances:
        cap["utterances"] = list(utterances)
    if outcomes:
        cap["outcomes"] = dict(outcomes)
    if physical:
        cap["_physical"] = dict(physical)
    return cap


def _calibration_caps():
    phys_pin = {
        "class": "physical",
        "plugin_id": "navigation.pose_motion",
        "resource_id": "rover.base",
        "provider_id": "pose_executor",
        "verifier_id": "pose_witness",
        "version": "1.5.9",
        "name": "move_to_pose",
        "content_digest": "sha256:" + "a" * 64,
        "binding": "sha256:" + "b" * 64,
    }
    caps = {
        "sensor_calibration_status": _make_cap("sensor_calibration_status", effect="read", endpoint="http://127.0.0.1:8120/status"),
        "inspect_calibration_view": _make_cap("inspect_calibration_view", effect="read", endpoint="http://127.0.0.1:8120/inspect"),
        "plan_capture_views": _make_cap("plan_capture_views", effect="read", endpoint="http://127.0.0.1:8120/plan"),
        "record_board_sample": _make_cap("record_board_sample", effect="idempotent", endpoint="http://127.0.0.1:8120/record"),
        "adjust_calibration_board": _make_cap("adjust_calibration_board", effect="idempotent", endpoint="http://127.0.0.1:8120/adjust"),
        "fit_sensor_extrinsics": _make_cap("fit_sensor_extrinsics", effect="idempotent", endpoint="http://127.0.0.1:8120/fit"),
        "verify_sensor_extrinsics": _make_cap("verify_sensor_extrinsics", effect="idempotent", endpoint="http://127.0.0.1:8120/verify"),
        "move_to_pose": {
            "id": "move_to_pose",
            "version": "1.5.9",
            "description": "移动到候选取景位",
            "effect": "actuation",
            "parameters": {"goal_ref": "string"},
            "_physical": phys_pin,
        },
    }
    return caps


def _survey_nav_caps():
    survey = json.loads((ROOT / "capabilities/hardware-autonomy/tools/survey-area.json").read_text(encoding="utf-8"))
    nav = json.loads((ROOT / "capabilities/hardware-autonomy/tools/navigate-survey-place.json").read_text(encoding="utf-8"))
    reloc = json.loads((ROOT / "capabilities/hardware-autonomy/tools/relocalize-outdoor-pose.json").read_text(encoding="utf-8"))
    caps = {
        "survey_area": survey,
        "navigate_survey_place": nav,
        "relocalize_outdoor_pose": reloc,
        "status": _make_cap("status", effect="read"),
        "inspect": _make_cap("inspect", effect="actuation", params={"points": "xy_list"}),
        "sensor_calibration_status": _make_cap("sensor_calibration_status", effect="read", endpoint="http://127.0.0.1:8120/status"),
    }
    return caps


class SkillWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.policy_path = ROOT / "calibration/station/feedback.json"
        self.grants_file = ROOT / "calibration/station/autonomous-board-motion.json"

    def test_ac1_builtin_skill_manifests_validate_digest_and_hot_reload(self):
        skills, errors = skill_workflows.load_skills(directory=ROOT / "plugins/skills")
        self.assertEqual(errors, [])
        by_id = {s["id"]: s for s in skills}
        self.assertEqual(
            set(by_id),
            {"sensor_calibration", "autonomous_exploration", "semantic_navigation", "outdoor_relocalization", "scan_session"},
        )
        for s in skills:
            self.assertEqual(len(s["digest"]), 64)
        scan_caps = {"manage_scan_session":{"parameters":{"action":"string","scan_id":"string"}}}
        for text, action in (("开始扫描","start"),("暂停扫描","pause"),("继续扫描","resume"),("结束扫描并保存地图","end")):
            match = skill_workflows.match_direct_request(text,scan_caps,skills=skills)
            self.assertEqual(match["steps"],[{"tool":"manage_scan_session","args":{"action":action,"scan_id":"current"}}])
        self.assertIsNone(skill_workflows.match_direct_request("返回起点",scan_caps,skills=skills))

        # Catalog summary reports missing atomic tools cleanly without failing
        cat_partial = skill_workflows.catalog_view({"survey_area": _survey_nav_caps()["survey_area"]})
        rows = {r["id"]: r for r in cat_partial["skills"]}
        self.assertTrue(rows["autonomous_exploration"]["ready"])
        self.assertFalse(rows["semantic_navigation"]["ready"])
        self.assertIn("navigate_survey_place", rows["semantic_navigation"]["missing_tools"])

        # Hot-plug directory: invalid skill manifest is reported in errors while valid skills remain active
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "broken.skill.json").write_text('{"schema_version": 99}', encoding="utf-8")
            (p / "custom.skill.json").write_text(json.dumps({
                "schema_version": 1,
                "id": "custom_nav",
                "version": "1.0.0",
                "name": "自定义巡航",
                "description": "热插拔 Skill 示例",
                "workflow_kind": "direct_workflow",
                "atomic_tools": ["navigate_survey_place"],
                "patterns": [{"rule": "c1", "tool": "navigate_survey_place", "regex": "^去(?P<p>.+)$", "arg_map": {"place": "p"}}],
            }), encoding="utf-8")
            loaded, errs = skill_workflows.load_skills(directory=p)
            self.assertEqual([s["id"] for s in loaded], ["custom_nav"])
            self.assertEqual(len(errs), 1)
            self.assertEqual(errs[0]["file"], "broken.skill.json")

    def test_ac2_sensor_calibration_skill_completes_full_loop_with_zero_llm_calls(self):
        caps = _calibration_caps()
        llm_calls = []

        def forbid_llm(*args, **kwargs):
            llm_calls.append(args)
            raise AssertionError("LLM must NOT be called during deterministic sensor_calibration skill workflow")

        task = {"id": "cal-skill-e2e", "text": "请帮我自主标定当前传感器", "steps": []}
        traces = []

        def trace(kind, data):
            traces.append((kind, data))

        env = {
            "EDGE_FEEDBACK_GOAL_MOTION_GRANTS": str(self.grants_file),
            "EDGE_SKILL_WORKFLOWS": "1",
        }
        with patch.dict(os.environ, env, clear=False):
            # Step 1: initial status inventory
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(prov, "skill/sensor_calibration@1.1.0")
            self.assertEqual(steps[-1]["tool"], "sensor_calibration_status")
            self.assertEqual(steps[-1]["feedback"]["skill"]["rule"], "cal.initial_status")
            steps[-1]["status"] = "SUCCEEDED"
            steps[-1]["evidence"] = {"outcome": "inventory", "enough_distinct_poses_for_fit": False, "candidate_ready": False}
            task["steps"] = steps

            # Step 2: inspect_calibration_view for front placement
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(steps[-1]["tool"], "inspect_calibration_view")
            steps[-1]["status"] = "SUCCEEDED"
            steps[-1]["operation_id"] = "cal-skill-e2e/step/2"
            steps[-1]["evidence"] = {
                "outcome": "distinct_pose",
                "front_placement_confirmed": True,
                "board_view_recordable": True,
            }
            task["steps"] = steps

            # Step 3: record_board_sample (pose 1)
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(steps[-1]["tool"], "record_board_sample")
            steps[-1]["status"] = "SUCCEEDED"
            steps[-1]["evidence"] = {"outcome": "new_sample_recorded", "board_view_recordable": False}
            task["steps"] = steps

            # Step 4: plan_capture_views
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(steps[-1]["tool"], "plan_capture_views")
            steps[-1]["status"] = "SUCCEEDED"
            steps[-1]["evidence"] = {
                "outcome": "candidate_views",
                "view_options": [
                    {
                        "ref": "view.low_value",
                        "base_xy_yaw": [0.1, 0.1, 0.0],
                        "fills_missing_side": False,
                        "new_rgb_cells": 1,
                        "corridor_risk": 0.45,
                        "clearance_margin_m": 0.25,
                    },
                    {
                        "ref": "view.best_left_side",
                        "base_xy_yaw": [-0.15, 0.35, -0.22],
                        "fills_missing_side": True,
                        "new_rgb_cells": 3,
                        "corridor_risk": 0.12,
                        "clearance_margin_m": 0.62,
                    },
                ],
            }
            task["steps"] = steps

            # Step 5: move_to_pose deterministically picks view.best_left_side + retains full physical_pin
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(steps[-1]["tool"], "move_to_pose")
            self.assertEqual(steps[-1]["args"], {"goal_ref": "view.best_left_side"})
            self.assertIn("physical_pin", steps[-1])
            self.assertEqual(steps[-1]["feedback"]["skill"]["id"], "sensor_calibration")
            steps[-1]["status"] = "SUCCEEDED"
            steps[-1]["operation_id"] = "cal-skill-e2e/step/5"
            steps[-1]["physical_pin"] = {**steps[-1]["physical_pin"], "reservation_id": "cal-skill-e2e/step/5"}
            steps[-1]["evidence"] = {
                "outcome": "arrived",
                "verifier_id": "pose_witness",
                "verification": {"operation_id": "cal-skill-e2e/step/5"},
            }
            task["steps"] = steps

            # Step 6: record_board_sample right after arrival (enough_distinct_poses_for_fit becomes True)
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(steps[-1]["tool"], "record_board_sample")
            steps[-1]["status"] = "SUCCEEDED"
            steps[-1]["evidence"] = {
                "outcome": "new_sample_recorded",
                "board_view_recordable": False,
                "enough_distinct_poses_for_fit": True,
                "candidate_ready": False,
            }
            task["steps"] = steps

            # Step 7: fit_sensor_extrinsics
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(steps[-1]["tool"], "fit_sensor_extrinsics")
            steps[-1]["status"] = "SUCCEEDED"
            steps[-1]["evidence"] = {"outcome": "candidate_fitted", "candidate_ready": True}
            task["steps"] = steps

            # Step 8: verify_sensor_extrinsics
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, trace, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(steps[-1]["tool"], "verify_sensor_extrinsics")
            self.assertEqual(prov, "skill/sensor_calibration@1.1.0")

        import service
        for verified, motion_receipt, expected_state in (
                (True, True, "SUCCEEDED"), (False, True, "PLANNING"), (True, False, "PLANNING")):
            with self.subTest(verified=verified, motion_receipt=motion_receipt), tempfile.TemporaryDirectory() as directory:
                journal = service.Journal(Path(directory))
                try:
                    journal.create(task["id"], task["text"])
                    final = journal.get(task["id"])
                    final.update(steps=deepcopy(steps), cursor=len(steps)-1, provider=prov)
                    if not motion_receipt:
                        final["steps"][4]["evidence"] = {}
                    op = f"{task['id']}/step/{len(steps)}"
                    service.verification.finish_step(journal, final, final["steps"][-1], op, {"verified": verified})
                    self.assertEqual(journal.get(task["id"])["state"], expected_state)
                finally:
                    journal.db.close()
                    journal.owner.close()

        self.assertEqual(llm_calls, [], "Zero LLM calls across the entire 8-step calibration workflow")
        self.assertEqual(len([k for k, _ in traces if k == "planner.skill_selected"]), 8)

    def test_ac2c_unmet_motion_allows_initial_read_then_bounded_fallback(self):
        caps = _calibration_caps()
        caps.pop("move_to_pose")  # Missing physical motion tool -> unmet_requirement = body.motion
        called = []

        def fake_llm(url, body, timeout):
            called.append(body)
            return {"goal": "sensor_calibration", "tool": "decline", "args": {}, "reason": "等待运动能力"}

        task = {"id": "cal-unmet", "text": "请帮我自主标定当前传感器", "steps": []}
        env = {"EDGE_FEEDBACK_GOAL_MOTION_GRANTS": str(self.grants_file), "EDGE_SKILL_WORKFLOWS": "1"}
        with patch.dict(os.environ, env, clear=False):
            prov, steps = planning.feedback_plan(
                task, caps, self.policy_path, None,
                model_profile={"version": "t", "protocol": "http-planner", "url": "http://127.0.0.1:9999/plan"},
                model_request=fake_llm,
                use_skills=True,
            )
            self.assertEqual(called, [])
            self.assertEqual(prov, "skill/sensor_calibration@1.1.0")
            self.assertEqual(steps[-1]["tool"], "sensor_calibration_status")
            self.assertEqual(steps[-1]["feedback"]["unmet_requirement"], "body.motion")
            self.assertNotIn("physical_pin", steps[-1])
            steps[-1].update(status="SUCCEEDED", evidence={"outcome": "inventory"})
            task["steps"] = steps
            with self.assertRaises(planning.Refused) as blocked:
                planning.feedback_plan(task, caps, self.policy_path, None,
                    model_profile={"version":"t", "protocol":"http-planner", "url":"http://localhost/plan"},
                    model_request=fake_llm, use_skills=True)
            self.assertEqual(blocked.exception.code, "planner.required_capability_unavailable")
            self.assertEqual(len(called), 1)
            with self.assertRaises(planning.Refused) as offline:
                planning.feedback_plan(task, caps, self.policy_path, None,
                    model_profile={"version": "t", "protocol": "http-planner", "url": ""},
                    model_request=fake_llm, use_skills=True)
            self.assertEqual(offline.exception.code, "planner.required_capability_unavailable")
            self.assertEqual(len(called), 1)

    def test_ac2c_station_request_binds_calibration_or_read_only_goal(self):
        import service

        env = {"EDGE_FEEDBACK_POLICY": str(self.policy_path), "EDGE_SKILL_WORKFLOWS": "1",
               "EDGE_FEEDBACK_GOAL_MOTION_GRANTS": str(self.grants_file)}
        requests = {
            "请帮我自主标定当前传感器": "verify_sensor_extrinsics",
            "请帮我标定当前传感器": "verify_sensor_extrinsics",
            "请勿自主标定当前传感器": "sensor_calibration_status",
            "能否自主标定当前传感器": "sensor_calibration_status",
            "请帮我自主标定当前传感器？": "sensor_calibration_status",
        }
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, env), \
             patch.object(service, "registry", return_value=_calibration_caps()), \
             patch.object(planning, "model_proposal", side_effect=AssertionError("unexpected model call")):
            journal = service.Journal(Path(directory))
            try:
                for index, (text, goal) in enumerate(requests.items()):
                    with self.subTest(text=text):
                        task_id = f"cal-station-{index}"
                        journal.create(task_id, text)
                        provider, steps = service.task_plan(journal, journal.get(task_id), None)
                        self.assertEqual(provider, "skill/sensor_calibration@1.1.0")
                        self.assertEqual([step["tool"] for step in steps], ["sensor_calibration_status"])
                        self.assertEqual(steps[0]["feedback"]["goal"]["tool"], goal)
                        self.assertEqual("station_grant" in steps[0]["feedback"], goal == "verify_sensor_extrinsics")
            finally:
                journal.db.close()
                journal.owner.close()

    def test_ac3c_named_survey_preserves_area_and_existing_admission(self):
        request = "请你帮我把校园教学区自主探索扫描一遍，建立好语义地图"
        instruction = request.removeprefix("请你帮我")
        caps = _survey_nav_caps()
        caps["survey_readiness"] = _make_cap("survey_readiness")
        profile = {"version": "t", "protocol": "http-planner", "url": "http://localhost/plan"}
        calls = []

        def model(_url, body, _timeout):
            calls.append({row["id"] for row in body["capabilities"]})
            return {"steps": [{"tool": "survey_area", "args": {"area": "校园教学区"}}], "reason": "模拟备用提议"}

        def plan(text, model_request=model):
            return planning.plan(text, caps, model_profile=profile, model_request=model_request, use_skills=True)

        with patch.dict(os.environ, {"EDGE_SKILL_DIR": str(ROOT / "plugins/skills"), "EDGE_SKILL_WORKFLOWS": "1"}):
            for text, area in ((request, "校园教学区"), ("把研发 A-2 区自主扫描一次并构建地图", "研发 A-2 区")):
                with self.subTest(text=text):
                    provider, steps = plan(text)
                    self.assertEqual(provider, "skill/autonomous_exploration@1.1.0")
                    self.assertEqual([(s["tool"], s["args"]) for s in steps], [("survey_area", {"area": area})])
                    station = skill_workflows.station_direct_matches(text)
                    self.assertEqual(len(station), 1)
                    self.assertEqual(station[0][1]["steps"], [{"tool": "survey_area", "args": {"area": area}}])
            self.assertEqual(calls, [])
            self.assertIsNone(skill_workflows.match_direct_request(request, {"status": caps["status"]}))
            for text in ("请勿" + instruction, "先别" + instruction, request + "？", "请问能否" + instruction):
                with self.subTest(text=text):
                    self.assertFalse(skill_workflows.station_direct_matches(text))
                    self.assertIsNone(skill_workflows.match_direct_request(text, caps))
                    with self.assertRaises(planning.Refused):
                        plan(text)
            self.assertNotIn("survey_area", calls[-1])

            def read_only(_url, body, _timeout):
                self.assertTrue(all(cap["effect"] == "read" for cap in body["capabilities"]))
                return {"steps": [{"tool": "survey_readiness", "args": {}}], "reason": "只查询建图准备状态"}

            _, steps = plan("请问能否" + instruction, read_only)
            self.assertEqual([s["tool"] for s in steps], ["survey_readiness"])
            for text in ("请看看怎么安排探索比较好", request + "，再帮我标定相机",
                         request.replace("校园教学区", "教学区或运动场"),
                         request.replace("校园教学区", "合适的区域"),
                         request.replace("校园教学区", "校园教学区先标定相机再")):
                with self.subTest(text=text):
                    self.assertFalse(skill_workflows.station_direct_matches(text))
                    self.assertIsNone(skill_workflows.match_direct_request(text, caps))

            with tempfile.TemporaryDirectory() as empty_dir, patch.dict(os.environ, {"EDGE_SKILL_DIR": empty_dir}):
                before = len(calls)
                provider, steps = plan(request)
                self.assertEqual(len(calls), before + 1)
                self.assertIn("survey_area", calls[-1])
                self.assertNotIn("skill", steps[0])
                self.assertEqual(provider, "http-planner")

    def test_ac3_exploration_and_navigation_skills_zero_llm_and_compound_fallback(self):
        caps = _survey_nav_caps()
        llm_calls = []

        def forbid_llm(*args, **kwargs):
            llm_calls.append(args)
            raise AssertionError("LLM must not be invoked for standard direct skills")

        with patch.dict(os.environ, {"EDGE_SKILL_WORKFLOWS": "1"}, clear=False):
            # 1. Autonomous exploration Skill (named & default)
            prov, steps = planning.plan("自主探索实验室走廊并建图", caps, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov, "skill/autonomous_exploration@1.1.0")
            self.assertEqual(steps[0]["tool"], "survey_area")
            self.assertEqual(steps[0]["args"], {"area": "实验室走廊"})

            prov2, steps2 = planning.plan("开始自主探索建图", caps, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov2, "skill/autonomous_exploration@1.1.0")
            self.assertEqual(steps2[0]["args"], {"area": "当前区域"})

            # 2. Semantic & topological loop navigation Skill + all-condition FAST-LIVO2+GPS relocalization Skill
            prov3, steps3 = planning.plan("顺时针绕着教学楼转一圈再回教学楼门厅", caps, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov3, "skill/semantic_navigation@1.6.0")
            self.assertEqual(steps3[0]["tool"], "navigate_survey_place")

            prov4, steps4 = planning.plan("前往右侧通行口", caps, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov4, "skill/semantic_navigation@1.6.0")
            self.assertEqual(steps4[0]["args"], {"place": "右侧通行口"})

            # Arrival-check questions MUST NEVER trigger navigate_survey_place
            for arrival_q in ("开到东侧大门了吗？", "开到东侧大门了吗", "到东侧大门了吗？", "有没有到达东侧大门", "Have we arrived at GATE-E?"):
                self.assertIsNone(skill_workflows.match_direct_request(arrival_q, caps), arrival_q)
                with self.assertRaises(planning.Refused) as arr_ctx:
                    planning.plan(arrival_q, caps, model_request=forbid_llm, use_skills=True)
                self.assertEqual(arr_ctx.exception.code, "planner.arrival_status_unknown", arrival_q)

            # Read-only location / GNSS query never triggers navigate_survey_place
            prov_q, steps_q = planning.plan("查一下当前经纬度", caps, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov_q, "local")
            self.assertEqual([s["tool"] for s in steps_q], ["status"])

            prov5, steps5 = planning.plan("开机自动重定位", caps, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov5, "skill/outdoor_relocalization@1.0.0")
            self.assertEqual(steps5[0]["tool"], "relocalize_outdoor_pose")
            self.assertEqual(steps5[0]["args"], {"mode": "auto"})

            prov6, steps6 = planning.plan("执行室内FAST-LIVO2重定位", caps, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov6, "skill/outdoor_relocalization@1.0.0")
            self.assertEqual(steps6[0]["args"], {"mode": "indoor_prior"})

            self.assertEqual(llm_calls, [])

            # 3. Cross-domain composite NL task bypasses single direct skill & reaches LLM with ALL atomic tools visible!
            seen_context = []

            def composite_llm(url, body, timeout):
                seen_context.append(body)
                return {
                    "steps": [
                        {"tool": "relocalize_outdoor_pose", "args": {"mode": "auto"}},
                        {"tool": "navigate_survey_place", "args": {"place": "教学楼门厅"}},
                        {"tool": "sensor_calibration_status", "args": {}},
                    ],
                    "reason": "先执行全局重定位再导航至门厅并核查标定状态",
                }

            prov_c, steps_c = planning.plan(
                "先执行GPS重定位，然后前往教学楼门厅，再帮我查询标定状态",
                caps,
                model_profile={"version": "t", "protocol": "http-planner", "url": "http://127.0.0.1:9999/plan"},
                model_request=composite_llm,
                use_skills=True,
            )
            self.assertEqual(len(seen_context), 1)
            tool_ids_for_llm = {c["id"] for c in seen_context[0]["capabilities"]}
            self.assertTrue(
                {"relocalize_outdoor_pose", "survey_area", "navigate_survey_place", "sensor_calibration_status", "status"}
                <= tool_ids_for_llm
            )
            self.assertEqual(
                [s["tool"] for s in steps_c],
                ["relocalize_outdoor_pose", "navigate_survey_place", "sensor_calibration_status"],
            )

        # 4. Kill switch EDGE_SKILL_WORKFLOWS=0 disables direct skill fast path cleanly
        with patch.dict(os.environ, {"EDGE_SKILL_WORKFLOWS": "0"}, clear=False):
            self.assertIsNone(skill_workflows.match_direct_request("前往右侧通行口", caps))


if __name__ == "__main__":
    unittest.main()
