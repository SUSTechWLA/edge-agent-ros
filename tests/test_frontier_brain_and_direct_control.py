"""Tests for SDD-070: Frontier Multi-Cloud Adapter, Edge-to-Cloud Self-Healing & 20Hz Direct Control."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model_provider"))

from agent.cloud_escalation import CloudEscalationCoordinator
from agent.module_journal import ModuleJournal
from edge_contracts.frontier_brain import (
    DIRECT_CONTROL_COMMAND_SCHEMA,
    REPAIR_PROPOSAL_SCHEMA,
    IncidentSnapshot,
    route_matches_provider,
    validate_direct_control_command,
    validate_repair_proposal,
)
import provider as mp_provider
import upstream as mp_upstream
from ros_adapter.contract import TelemetrySample, load_embodiment_manifest
from ros_adapter.frontier_direct_control import FrontierDirectControlSession


class FrontierBrainAndDirectControlTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.lingao_manifest = load_embodiment_manifest(
            ROOT / "ros_adapter" / "manifests" / "lingao_orin_nx_wheeled.json"
        )
        self.go1_manifest = load_embodiment_manifest(
            ROOT / "ros_adapter" / "manifests" / "unitree_go1_quadruped.json"
        )

    def test_ac1_multi_cloud_anthropic_openai_gemini_translation_and_schema(self) -> None:
        """AC-1: model_provider translates Claude, GPT-Astra, and Gemini with strict schema & secret isolation."""
        journal = ModuleJournal(self.tmp / "mp-journal.sqlite")
        self.addCleanup(journal.close)
        routes_dir = self.tmp / "routes"
        routes_dir.mkdir()
        (routes_dir / "routes.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "routes": {
                        "qwen3:8b": {"provider": "ollama", "model": "qwen3:8b"},
                        "claude-sonnet-4-5": {"provider": "anthropic", "model": "claude-sonnet-4-5"},
                        "gpt-astra": {"provider": "openai", "model": "gpt-4o"},
                        "gemini-2.5-pro": {"provider": "gemini", "model": "gemini-2.5-pro"},
                    },
                }
            ),
            encoding="utf-8",
        )
        adapter = mp_provider.Adapter(routes_dir, journal)

        # 1. Anthropic Claude Messages translation (with system separation, think budget, and fenced JSON stripping)
        claude_captured: list[tuple[str, dict]] = []

        def fake_claude_transport(prov, path, payload):
            claude_captured.append((prov, payload))
            return {
                "id": "msg_01",
                "stop_reason": "end_turn",
                "content": [
                    {"type": "thinking", "thinking": "internal analysis"},
                    {
                        "type": "text",
                        "text": '```json\n{"kind":"REPLAN_SUBGOALS","diagnosis":"绕开拥堵正门改走东侧门","detour_waypoints_xy":[[2.5,1.2]]}\n```',
                    },
                ],
                "usage": {"input_tokens": 120, "output_tokens": 45},
            }

        res_claude = adapter.invoke(
            "/api/chat",
            {
                "model": "claude-sonnet-4-5",
                "stream": False,
                "think": True,
                "format": REPAIR_PROPOSAL_SCHEMA,
                "options": {"temperature": 0, "num_predict": 1024},
                "messages": [
                    {"role": "system", "content": "Repair system prompt"},
                    {"role": "user", "content": '{"fault":"corridor_blocked"}'},
                ],
            },
            transport=fake_claude_transport,
        )
        self.assertEqual(claude_captured[0][0], "anthropic")
        self.assertIn("Repair system prompt", claude_captured[0][1]["system"])
        self.assertIn("Follow this JSON Schema exactly", claude_captured[0][1]["system"])
        self.assertEqual(claude_captured[0][1]["thinking"]["type"], "enabled")
        self.assertEqual(res_claude["eval_count"], 45)
        parsed = json.loads(res_claude["message"]["content"])
        self.assertEqual(parsed["kind"], "REPLAN_SUBGOALS")

        # 2. OpenAI GPT-Astra & Google Gemini translation
        for alias, expected_prov in (("gpt-astra", "openai"), ("gemini-2.5-pro", "gemini")):
            captured_oa: list[tuple[str, dict]] = []
            res_oa = adapter.invoke(
                "/api/chat",
                {
                    "model": alias,
                    "stream": False,
                    "format": DIRECT_CONTROL_COMMAND_SCHEMA,
                    "messages": [{"role": "user", "content": "step forward"}],
                },
                transport=lambda prov, path, payload: (
                    captured_oa.append((prov, payload))
                    or {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "content": '{"primitive":"BODY_DELTA_POSE","reason":"前进0.3米","dx_m":0.3,"dy_m":0.0,"dyaw_deg":0.0}'
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 60, "completion_tokens": 28},
                    }
                ),
            )
            self.assertEqual(captured_oa[0][0], expected_prov)
            self.assertEqual(captured_oa[0][1]["response_format"], {"type": "json_object"})
            self.assertEqual(json.loads(res_oa["message"]["content"])["primitive"], "BODY_DELTA_POSE")

        # 3. Upstream auth headers & missing key protection
        key_file = self.tmp / "claude.key"
        key_file.write_text("sk-ant-synthetic-test", encoding="ascii")
        with patch.object(mp_upstream, "Path", return_value=key_file), patch.object(
            mp_upstream, "fetch", return_value={"reply": {"ok": True}}
        ) as mock_fetch:
            mp_upstream.exchange("anthropic", "/api/chat", {"model": "claude-sonnet-4-5"})
            self.assertEqual(mock_fetch.call_args.args[0], "https://api.anthropic.com/v1/messages")
            self.assertEqual(mock_fetch.call_args.args[2]["x-api-key"], "sk-ant-synthetic-test")
            self.assertEqual(mock_fetch.call_args.args[2]["anthropic-version"], "2023-06-01")

        # 4. Route namespace enforcement
        self.assertTrue(route_matches_provider("claude-opus-4-6", "anthropic"))
        self.assertTrue(route_matches_provider("astra-v1", "openai"))
        self.assertFalse(route_matches_provider("claude-opus-4-6", "ollama"))
        self.assertTrue(route_matches_provider("qwen3.5:2b", "llamacpp"))
        self.assertTrue(route_matches_provider("qwen3:1.7b", "llamacpp"))
        for alias in ("claude-opus-4-6", "gpt-4o", "astra-v1", "gemini-2.5-pro", "deepseek-flash"):
            self.assertFalse(route_matches_provider(alias, "llamacpp"))
        self.assertFalse(route_matches_provider("qwen3:8b", "openai"))

        # Zero secret or prompt leak in ModuleJournal
        events_dump = json.dumps(
            [json.loads(r[0]) for r in journal.db.execute("SELECT event FROM module_bus_events").fetchall()]
        )
        self.assertNotIn("sk-ant-synthetic-test", events_dump)
        self.assertNotIn("corridor_blocked", events_dump)

    def test_ac2_and_ac3_cloud_escalation_self_healing_budget_and_safety_latches(self) -> None:
        """AC-2 & AC-3: Escalates eligible bottlenecks with budget cap, blocks hard safety latches, and falls back offline."""
        journal = ModuleJournal(self.tmp / "esc-journal.sqlite")
        self.addCleanup(journal.close)

        cloud_calls = 0

        def fake_cloud(url: str, body: dict, timeout_s: float) -> dict:
            nonlocal cloud_calls
            cloud_calls += 1
            return {
                "done": True,
                "message": {
                    "content": json.dumps(
                        {
                            "kind": "REPLAN_SUBGOALS",
                            "diagnosis": "前方走廊临时堆物，建议经东侧缓冲点 (3.2, 1.4) 绕行至前广场",
                            "detour_waypoints_xy": [[3.2, 1.4]],
                            "fallback_place": "校园前广场",
                        },
                        ensure_ascii=False,
                    )
                },
            }

        coord = CloudEscalationCoordinator(
            model_url="http://127.0.0.1:8134",
            cloud_model="claude-sonnet-4-5",
            journal=journal,
            max_escalations_per_task=2,
            transport=fake_cloud,
        )

        # AC-3a: Hard safety latches MUST NEVER call cloud LLM
        for forbidden_code in ("estop_latched", "inter_sensor_stamp_skew", "recovery_required_unsettled"):
            bad_snap = IncidentSnapshot(
                task_id="task-safety-01",
                operation_id="op-1",
                fault_code=forbidden_code,
                goal_text="前往前广场",
                pose_xy_yaw=(0.0, 0.0, 0.0),
                locomotion_profile="lingao_wheeled",
                allow_steppable=False,
                slam_state="INDOOR_ODOM_HOLD",
                min_clearance_m=1.2,
            )
            out = coord.escalate(bad_snap)
            self.assertEqual(out.status, "ESCALATION_FORBIDDEN_SAFETY_LATCH")
            self.assertIsNone(out.proposal)
        self.assertEqual(cloud_calls, 0)

        # AC-2: Eligible bottleneck escalates and returns validated RepairProposal
        good_snap = IncidentSnapshot(
            task_id="task-heal-01",
            operation_id="op-heal-1",
            fault_code="corridor_blocked",
            goal_text="前往教学楼外广场",
            pose_xy_yaw=(1.0, 0.5, 0.0),
            locomotion_profile="lingao_wheeled",
            allow_steppable=False,
            slam_state="INDOOR_ODOM_HOLD",
            min_clearance_m=0.45,
            known_places=("教学楼门厅", "校园前广场"),
        )
        healed_1 = coord.escalate(good_snap)
        self.assertEqual(healed_1.status, "REPAIRED")
        assert healed_1.proposal is not None
        self.assertEqual(healed_1.proposal.kind, "REPLAN_SUBGOALS")
        self.assertEqual(healed_1.proposal.detour_waypoints_xy, ((3.2, 1.4),))
        self.assertEqual(cloud_calls, 1)

        healed_2 = coord.escalate(good_snap)
        self.assertEqual(healed_2.status, "REPAIRED")
        self.assertEqual(cloud_calls, 2)

        # 3rd escalation on same task hits budget cap without contacting cloud
        exhausted = coord.escalate(good_snap)
        self.assertEqual(exhausted.status, "BUDGET_EXHAUSTED")
        self.assertEqual(cloud_calls, 2)

        # AC-3b: Offline / unreachable cloud falls back gracefully without raising
        offline_coord = CloudEscalationCoordinator(
            model_url="http://127.0.0.1:8134",
            cloud_model="gpt-astra",
            journal=journal,
            transport=lambda *_: (_ for _ in ()).throw(OSError("network unreachable")),
        )
        fb = offline_coord.escalate(
            IncidentSnapshot(
                task_id="task-offline-01",
                operation_id="op-off-1",
                fault_code="slam_degraded",
                goal_text="继续巡检",
                pose_xy_yaw=(0.0, 0.0, 0.0),
                locomotion_profile="lingao_wheeled",
                allow_steppable=False,
                slam_state="DEGRADED",
                min_clearance_m=1.5,
            )
        )
        self.assertEqual(fb.status, "CLOUD_FALLBACK")
        self.assertIsNone(fb.proposal)

        # Hallucinated unknown place is rejected
        with self.assertRaisesRegex(ValueError, "fallback_place_not_in_known_places"):
            validate_repair_proposal(
                {"kind": "REPLAN_SUBGOALS", "diagnosis": "test", "fallback_place": "不存在的太空站"},
                known_places=("教学楼门厅",),
            )

        # End-to-end Survey._try_cloud_mapless_escalation hook resolves natural-language relative intent
        from exploration.survey_session import Survey

        survey_cfg = {
            "environment": "hardware",
            "allow_mapless_navigation": True,
            "locomotion_profile": "lingao_wheeled",
            "area": {"bounds": [-20.0, -20.0, 20.0, 20.0], "aliases": ["测试区"]},
        }
        survey = Survey(
            rover=None,
            config=survey_cfg,
            state=self.tmp / "survey-state.json",
            directory=None,
            agent=None,
            cloud_escalator=CloudEscalationCoordinator(
                model_url="http://127.0.0.1:8134",
                cloud_model="gpt-astra",
                transport=lambda *_: {
                    "message": {
                        "content": json.dumps(
                            {
                                "kind": "REPLAN_SUBGOALS",
                                "diagnosis": "推断前方安全探测点为 (2.8, 0.4)",
                                "detour_waypoints_xy": [[2.8, 0.4]],
                            }
                        )
                    }
                },
            ),
        )
        row: dict = {"id": "mapless-cloud-task-1"}
        healed_goal = survey._try_cloud_mapless_escalation(
            row, "绕开锥桶往前探查三米", {"pose": {"x": 0.0, "y": 0.0, "yaw": 0.0}, "min_clearance_m": 1.8}
        )
        self.assertIsNotNone(healed_goal)
        assert healed_goal is not None
        self.assertEqual(healed_goal[0], [2.8, 0.4])
        self.assertIn("gpt-astra", healed_goal[2])
        self.assertEqual(row["cloud_escalation"]["status"], "REPAIRED")

    def test_ac4_slow_frontier_model_direct_control_pulse_delta_and_auto_settle(self) -> None:
        """AC-4: Slow cloud model (2.5s gap) drives robot via bounded pulses & delta poses with SafeHold settle."""
        session = FrontierDirectControlSession(self.lingao_manifest, tick_hz=20.0)
        lease = session.acquire_lease(actor="frontier.gpt-astra")

        # Simulated 20 Hz robot physics state
        sim = {"t": 10.0, "x": 0.0, "y": 0.0, "yaw": 0.0, "clear": 2.5, "actuations": []}

        def read_tel() -> TelemetrySample:
            return TelemetrySample(
                stamp_ns=int(sim["t"] * 1e9),
                monotonic_s=sim["t"],
                x_m=sim["x"],
                y_m=sim["y"],
                z_m=0.0,
                yaw_rad=sim["yaw"],
                linear_speed_mps=0.0,
                angular_speed_radps=0.0,
                frame_id="odom",
                child_frame_id="base_foot",
                min_perimeter_range_m=sim["clear"],
            )

        def apply_act(act) -> None:
            sim["actuations"].append(act)
            dt = session.dt_s
            sim["t"] += dt
            sim["yaw"] += act.angular_z_radps * dt
            sim["x"] += act.linear_x_mps * math.cos(sim["yaw"]) * dt
            sim["y"] += act.linear_x_mps * math.sin(sim["yaw"]) * dt

        # 1. BOUNDED_TWIST_PULSE: 500 ms at 0.20 m/s -> 10 active ticks + 1 SafeHold settle tick!
        receipt_pulse = session.execute_primitive(
            {
                "primitive": "BOUNDED_TWIST_PULSE",
                "reason": "缓慢向门洞推进半秒观察视野",
                "linear_x_mps": 0.20,
                "angular_z_radps": 0.0,
                "duration_ms": 500,
            },
            lease_id=lease,
            operation_id="direct-op-1",
            read_telemetry=read_tel,
            apply_actuation=apply_act,
            clock=lambda: sim["t"],
        )
        self.assertEqual(receipt_pulse.outcome, "COMPLETED_AND_SETTLED")
        self.assertEqual(receipt_pulse.ticks_executed, 10)
        self.assertTrue(receipt_pulse.settled_in_safe_hold)
        self.assertGreater(receipt_pulse.actual_dx_m, 0.06)
        self.assertEqual(sim["actuations"][-1].linear_x_mps, 0.0)

        # Simulate 2.5 seconds of slow cloud LLM thinking: robot receives idle_hold_tick (0.0 m/s) -> ZERO blind drift!
        x_before_think = sim["x"]
        for _ in range(50):  # 50 * 50ms = 2.5s
            apply_act(session.idle_hold_tick())
        self.assertAlmostEqual(sim["x"], x_before_think, places=6)

        # 2. Closed-loop multi-turn step_with_frontier_model using BODY_DELTA_POSE -> HOLD_AND_FINISH
        model_turns = iter(
            [
                {"primitive": "BODY_DELTA_POSE", "reason": "微步前进0.30米对齐门口", "dx_m": 0.30, "dy_m": 0.0, "dyaw_deg": 0.0, "max_speed_mps": 0.22},
                {"primitive": "HOLD_AND_FINISH", "reason": "已抵达目标观测位姿"},
            ]
        )
        r1 = session.step_with_frontier_model(
            goal_text="微步对齐前门",
            observation_summary={"door_visible": True},
            last_receipt=receipt_pulse,
            lease_id=lease,
            operation_id="direct-op-2",
            model_url="http://127.0.0.1:8134",
            frontier_model="claude-sonnet-4-5",
            read_telemetry=read_tel,
            apply_actuation=apply_act,
            clock=lambda: sim["t"],
            transport=lambda url, body, tout: {"message": {"content": json.dumps(next(model_turns))}},
        )
        self.assertEqual(r1.outcome, "COMPLETED_AND_SETTLED")
        self.assertAlmostEqual(r1.actual_dx_m, 0.30, delta=0.04)

        r2 = session.step_with_frontier_model(
            goal_text="微步对齐前门",
            observation_summary={"door_centered": True},
            last_receipt=r1,
            lease_id=lease,
            operation_id="direct-op-3",
            model_url="http://127.0.0.1:8134",
            frontier_model="claude-sonnet-4-5",
            read_telemetry=read_tel,
            apply_actuation=apply_act,
            clock=lambda: sim["t"],
            transport=lambda url, body, tout: {"message": {"content": json.dumps(next(model_turns))}},
        )
        self.assertEqual(r2.outcome, "GOAL_COMPLETED")

        # 3. Cross-morphology DOF validation: wheeled rejects gripper_width; quadruped admits body_height
        bad_dof = session.execute_primitive(
            {"primitive": "MORPHOLOGY_ACTION", "reason": "抓起物体", "morphology_dof": "gripper_width", "morphology_target": 0.05},
            lease_id=lease,
            operation_id="direct-op-4",
            read_telemetry=read_tel,
            apply_actuation=apply_act,
            clock=lambda: sim["t"],
        )
        self.assertEqual(bad_dof.outcome, "UNSUPPORTED_MORPHOLOGY_DOF")

        quad_session = FrontierDirectControlSession(self.go1_manifest, tick_hz=20.0)
        q_lease = quad_session.acquire_lease(actor="frontier.claude-opus-4-6")
        ok_dof = quad_session.execute_primitive(
            {"primitive": "MORPHOLOGY_ACTION", "reason": "升高机身越过路缘", "morphology_dof": "body_height", "morphology_target": 0.32},
            lease_id=q_lease,
            operation_id="quad-op-1",
            read_telemetry=read_tel,
            apply_actuation=apply_act,
            clock=lambda: sim["t"],
        )
        self.assertEqual(ok_dof.outcome, "COMPLETED_AND_SETTLED")

        # Excessive single-pulse displacement (>0.50m) is rejected at contract validation
        with self.assertRaisesRegex(ValueError, "pulse_predicted_displacement_exceeds_bound"):
            validate_direct_control_command(
                {"primitive": "BOUNDED_TWIST_PULSE", "reason": "too fast", "linear_x_mps": 0.50, "duration_ms": 1400}
            )

    def test_ac5_safety_shield_vetoes_obstacle_stale_telemetry_and_estop(self) -> None:
        """AC-5: 20Hz SafetyShield immediately vetoes hallucinated forward motion into obstacles or stale sensors."""
        session = FrontierDirectControlSession(self.lingao_manifest, tick_hz=20.0)
        lease = session.acquire_lease(actor="frontier.claude-sonnet-4-5")
        emitted = []

        # 1. Obstacle at 0.28 m (< 0.30m footprint + 0.16m estop margin = 0.46m!) -> immediate SHIELD_VETO_OBSTACLE!
        obs_receipt = session.execute_primitive(
            {"primitive": "BOUNDED_TWIST_PULSE", "reason": "向前冲", "linear_x_mps": 0.22, "duration_ms": 600},
            lease_id=lease,
            operation_id="veto-obs-1",
            read_telemetry=lambda: TelemetrySample(
                stamp_ns=1_000_000_000,
                monotonic_s=50.0,
                x_m=0.0,
                y_m=0.0,
                z_m=0.0,
                yaw_rad=0.0,
                linear_speed_mps=0.0,
                angular_speed_radps=0.0,
                min_perimeter_range_m=0.28,
            ),
            apply_actuation=emitted.append,
            clock=lambda: 50.0,
        )
        self.assertEqual(obs_receipt.outcome, "SHIELD_VETO_OBSTACLE")
        self.assertEqual(obs_receipt.ticks_executed, 1)
        self.assertTrue(all(a.linear_x_mps == 0.0 for a in emitted))

        # 2. Stale telemetry (age 1.2s > 0.5s) -> SHIELD_VETO_STALE_TELEMETRY
        stale_receipt = session.execute_primitive(
            {"primitive": "BOUNDED_TWIST_PULSE", "reason": "继续走", "linear_x_mps": 0.15, "duration_ms": 400},
            lease_id=lease,
            operation_id="veto-stale-1",
            read_telemetry=lambda: TelemetrySample(
                stamp_ns=1_000_000_000,
                monotonic_s=48.8,
                x_m=0.0,
                y_m=0.0,
                z_m=0.0,
                yaw_rad=0.0,
                linear_speed_mps=0.0,
                angular_speed_radps=0.0,
                min_perimeter_range_m=3.0,
            ),
            apply_actuation=emitted.append,
            clock=lambda: 50.0,
        )
        self.assertEqual(stale_receipt.outcome, "SHIELD_VETO_STALE_TELEMETRY")

        # 3. E-stop latched -> SHIELD_VETO_ESTOP
        session.trigger_estop()
        estop_receipt = session.execute_primitive(
            {"primitive": "BOUNDED_TWIST_PULSE", "reason": "尝试移动", "linear_x_mps": 0.15, "duration_ms": 400},
            lease_id=lease,
            operation_id="veto-estop-1",
            read_telemetry=lambda: TelemetrySample(
                stamp_ns=1_000_000_000,
                monotonic_s=50.0,
                x_m=0.0,
                y_m=0.0,
                z_m=0.0,
                yaw_rad=0.0,
                linear_speed_mps=0.0,
                angular_speed_radps=0.0,
                min_perimeter_range_m=3.0,
            ),
            apply_actuation=emitted.append,
            clock=lambda: 50.0,
        )
        self.assertEqual(estop_receipt.outcome, "SHIELD_VETO_ESTOP")

    def test_ac6_and_ac7_dual_path_takeover_writes_script_and_bottom_shield_catches_bad_commands(self) -> None:
        """AC-6 & AC-7: Normal tasks stay on Edge Path; stalled tasks switch to Path-2 where GPT-Astra writes scripts under bottom-layer shield."""
        from frontier_harness import (
            DualPathTaskRouter,
            FrontierTakeoverAgent,
            SkillExperienceStore,
        )

        router = DualPathTaskRouter(takeover_enabled=True)
        self.assertEqual(router.framework_planner_model, "qwen3.5:2b")

        # 1. Normal task solved by Edge Native Path -> Path 2 never touched!
        takeover_invocations = 0
        normal_out = router.execute_dual_path(
            "前往教学楼门厅",
            run_edge_path=lambda g: {"status": "SUCCEEDED", "goal": g},
            run_frontier_takeover=lambda *_: (
                (_ for _ in ()).throw(AssertionError("should not escalate when edge succeeds"))
            ),
        )
        self.assertEqual(normal_out["path_used"], "EDGE_NATIVE_PATH")

        # 2. Hard safety latch -> blocked immediately, Path 2 never touched!
        estop_out = router.execute_dual_path(
            "前往前广场",
            run_edge_path=lambda _g: {"status": "BLOCKED", "fault_code": "estop_latched"},
            run_frontier_takeover=lambda *_: (
                (_ for _ in ()).throw(AssertionError("should not escalate on estop_latched"))
            ),
        )
        self.assertEqual(estop_out["path_used"], "BLOCKED_BY_SAFETY_LATCH")

        # 3. Edge stalls in blind alley (front=0.26m blocked, rear=2.40m clear!) -> escalates to Path 2!
        session = FrontierDirectControlSession(self.lingao_manifest, tick_hz=20.0)
        lease = session.acquire_lease(actor="frontier.gpt-astra")
        world = {"t": 100.0, "x": 0.0, "y": 0.0, "yaw": 0.0, "safe_holds": 0}

        def current_sectors() -> dict[str, float]:
            # Front wall is at x = +0.26m; backing up to x < -0.10m opens front & right corridor!
            front_dist = max(0.05, 0.26 - world["x"]) if abs(world["yaw"]) < 0.4 else 2.50
            return {"front": round(front_dist, 3), "rear": 2.40, "left": 0.60, "right": 2.50}

        def read_tel() -> TelemetrySample:
            sec = current_sectors()
            return TelemetrySample(
                stamp_ns=int(world["t"] * 1e9),
                monotonic_s=world["t"],
                x_m=world["x"],
                y_m=world["y"],
                z_m=0.0,
                yaw_rad=world["yaw"],
                linear_speed_mps=0.0,
                angular_speed_radps=0.0,
                min_perimeter_range_m=min(sec.values()),
                sector_clearances_m=sec,
            )

        def apply_act(act) -> None:
            dt = session.dt_s
            world["t"] += dt
            world["yaw"] += act.angular_z_radps * dt
            world["x"] += act.linear_x_mps * math.cos(world["yaw"]) * dt
            world["y"] += act.linear_x_mps * math.sin(world["yaw"]) * dt

        # First Verify SafetyShield directly rejects wildly unreasonable speed (e.g. 4.5 m/s bug in script)
        wild_decision = session.shield.evaluate_tick(
            desired_vx=4.5,
            desired_vy=0.0,
            desired_vz=0.0,
            desired_wz=0.0,
            telemetry=read_tel(),
            now_monotonic_s=world["t"],
        )
        self.assertFalse(wild_decision.admitted)
        self.assertEqual(wild_decision.veto_code, "SHIELD_VETO_UNREASONABLE_COMMAND")
        self.assertEqual(wild_decision.actuation.linear_x_mps, 0.0)

        op_seq = [0]

        def dispatch_prim(raw_cmd: dict) -> dict:
            op_seq[0] += 1
            rec = session.execute_primitive(
                raw_cmd,
                lease_id=lease,
                operation_id=f"takeover-step-{op_seq[0]}",
                read_telemetry=read_tel,
                apply_actuation=apply_act,
                clock=lambda: world["t"],
            )
            return rec.to_dict()

        def sense_dict() -> dict:
            return {
                "x_m": round(world["x"], 3),
                "y_m": round(world["y"], 3),
                "yaw_deg": round(math.degrees(world["yaw"]), 2),
                "sectors_m": current_sectors(),
            }

        # Turn 1: GPT-Astra writes a naive forward script -> bottom-layer SafetyShield vetoes it (SHIELD_VETO_OBSTACLE)!
        bad_forward_script = """
def run_skill(obs, robot):
    r = robot.drive_pulse(vx=0.22, wz=0.0, duration_ms=500, reason="blind_forward_attempt")
    robot.log("first_try=" + r["outcome"])
    return r
"""
        # Turn 2: Seeing SHIELD_VETO_OBSTACLE and rear=2.40m, GPT-Astra writes a smart reverse-escape & turn script!
        smart_escape_script = """
def run_skill(obs, robot):
    if obs["sectors_m"]["front"] < 0.45 and obs["sectors_m"]["rear"] > 0.80:
        r1 = robot.drive_pulse(vx=-0.12, wz=0.0, duration_ms=1200, reason="reverse_out_of_dead_end")
        r2 = robot.move_delta(dx_m=0.0, dy_m=0.0, dyaw_deg=-45.0, max_speed_mps=0.20, reason="turn_to_open_right")
        r3 = robot.move_delta(dx_m=0.35, dy_m=0.0, dyaw_deg=0.0, max_speed_mps=0.22, reason="advance_into_open_corridor")
        return {"r1": r1["outcome"], "r2": r2["outcome"], "r3": r3["outcome"]}
    return {"skipped": True}
"""
        script_turns = iter(
            [
                {
                    "tool": "synthesize_and_run_skill",
                    "thought": "先写脚本试探向前推进",
                    "skill_name": "naive_forward",
                    "skill_code": bad_forward_script,
                },
                {
                    "tool": "synthesize_and_run_skill",
                    "thought": "底层SafetyShield拦截了前冲(front=0.26m)，观察到rear=2.40m空旷，改写倒车脱困并右转45度脚本",
                    "skill_name": "reverse_and_turn_escape",
                    "skill_code": smart_escape_script,
                },
                {
                    "tool": "complete_takeover",
                    "thought": "已成功倒车脱困并驶入右侧开阔通道",
                    "summary": "通过现场编写倒车与转向微步脚本完成死胡同脱困",
                },
            ]
        )

        exp_store = SkillExperienceStore(self.tmp / "skill-exp")
        agent = FrontierTakeoverAgent(
            model_url="http://127.0.0.1:8134",
            frontier_model="gpt-astra",
            experience_store=exp_store,
            transport=lambda _url, _body, _tout: {"message": {"content": json.dumps(next(script_turns), ensure_ascii=False)}},
        )

        def run_takeover_cb(goal: str, edge_ctx: dict) -> dict:
            nonlocal takeover_invocations
            takeover_invocations += 1
            res = agent.run_takeover(
                task_id="task-alley-escape-01",
                goal_text=goal,
                edge_failure_context=edge_ctx,
                sense_fn=sense_dict,
                dispatch_primitive=dispatch_prim,
                safe_hold_fn=lambda: world.__setitem__("safe_holds", world["safe_holds"] + 1),
                goal_verifier=lambda obs: (obs["sectors_m"]["front"] > 1.5 and obs["y_m"] < -0.10, "escaped_dead_end"),
            )
            return res.to_dict()

        escalated_out = router.execute_dual_path(
            "从狭窄死胡同脱困并转入右侧走廊",
            run_edge_path=lambda _g: {"status": "BLOCKED", "fault_code": "corridor_blocked"},
            run_frontier_takeover=run_takeover_cb,
        )
        self.assertEqual(escalated_out["path_used"], "FRONTIER_AGENTIC_TAKEOVER_PATH")
        self.assertEqual(takeover_invocations, 1)
        self.assertEqual(escalated_out["result"]["status"], "SUCCEEDED")
        self.assertTrue(escalated_out["result"]["verified_by_witness"])
        # Turn 1 forward attempt was vetoed by bottom-layer shield!
        t1_report = escalated_out["result"]["trace"][0]["feedback"]["skill_report"]
        self.assertEqual(t1_report["veto_count"], 1)
        self.assertEqual(t1_report["receipts"][0]["outcome"], "SHIELD_VETO_OBSTACLE")
        # Turn 2 reverse-escape succeeded with 0 vetoes!
        t2_report = escalated_out["result"]["trace"][1]["feedback"]["skill_report"]
        self.assertEqual(t2_report["veto_count"], 0)
        self.assertGreaterEqual(len(exp_store.list_skills()), 1)
        self.assertGreater(world["safe_holds"], 0)

    def test_ac8_sandbox_blocks_escapes_infinite_loops_and_mcp_server_works(self) -> None:
        """AC-8: AST sandbox blocks imports/dunders/infinite loops with SafeHold; MCP server handles Codex/Claude calls."""
        from frontier_harness import EdgeRobotMCPServer, SandboxedSkillRunner

        holds = [0]
        runner = SandboxedSkillRunner(max_loop_iters=50, max_motion_calls=4)

        # 1. Malicious import / file access rejected before execution
        for bad_code in (
            "import os\ndef run_skill(obs, robot): return os.listdir('.')",
            "def run_skill(obs, robot): return obs.__class__.__mro__",
            "def run_skill(obs, robot): return open('/etc/hosts').read()",
        ):
            rep = runner.run(
                skill_name="bad",
                code=bad_code,
                initial_obs={},
                sense_fn=lambda: {},
                dispatch_primitive=lambda _c: {"outcome": "OK"},
                safe_hold_fn=lambda: holds.__setitem__(0, holds[0] + 1),
            )
            self.assertEqual(rep.status, "AST_REJECTED")

        # 2. Infinite loop in generated script is deterministically cut off & SafeHold engaged
        loop_rep = runner.run(
            skill_name="inf_loop",
            code="def run_skill(obs, robot):\n    i = 0\n    while True:\n        i += 1\n    return i\n",
            initial_obs={},
            sense_fn=lambda: {},
            dispatch_primitive=lambda _c: {"outcome": "OK"},
            safe_hold_fn=lambda: holds.__setitem__(0, holds[0] + 1),
        )
        self.assertEqual(loop_rep.status, "BUDGET_EXCEEDED_SAFE_HELD")
        self.assertGreaterEqual(holds[0], 4)

        # 3. Standard JSON-RPC 2.0 MCP Server for Codex CLI / Claude Code
        mcp = EdgeRobotMCPServer(
            sense_fn=lambda: {"x_m": 1.2, "sectors_m": {"front": 2.0}},
            dispatch_primitive=lambda c: {"outcome": "COMPLETED_AND_SETTLED", "primitive": c["primitive"]},
            safe_hold_fn=lambda: holds.__setitem__(0, holds[0] + 1),
            inspect_graph_fn=lambda: {"ready": True, "nodes": ["edge_core", "edge_gateway"]},
        )
        init_res = mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init_res is not None
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "edge-agent-ros-frontier-harness")

        tools_res = mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools_res is not None
        tool_names = {t["name"] for t in tools_res["result"]["tools"]}
        self.assertIn("synthesize_and_run_skill", tool_names)
        self.assertIn("pulse_twist", tool_names)

        call_res = mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "synthesize_and_run_skill",
                    "arguments": {
                        "skill_name": "mcp_probe",
                        "skill_code": "def run_skill(obs, robot):\n    r = robot.move_delta(dx_m=0.2, dyaw_deg=0.0)\n    return r['outcome']\n",
                    },
                },
            }
        )
        assert call_res is not None
        self.assertFalse(call_res["result"]["isError"])
        body = json.loads(call_res["result"]["content"][0]["text"])
        self.assertEqual(body["status"], "SKILL_COMPLETED")
        self.assertEqual(body["return_value"], "COMPLETED_AND_SETTLED")

    def test_ac9_path1_supports_cloud_models_and_path2_enforces_five_freedom_restrictions(self) -> None:
        """AC-9: Path 1 natively uses cloud models; Path 2 enforces hardware ACK, FreedomTier, geofence, and circuit breaker."""
        from edge_contracts.frontier_brain import TakeoverPolicy
        from frontier_harness import DualPathTaskRouter, FrontierTakeoverAgent

        # 1. Path 1 using cloud model (claude-sonnet-4-5) solves structured task without opening Path 2!
        cloud_framework_router = DualPathTaskRouter(
            framework_planner_model="claude-sonnet-4-5",
            policy=TakeoverPolicy(freedom_tier="SANDBOXED_SCRIPT", max_spatial_radius_m=3.0),
        )
        p1_res = cloud_framework_router.execute_dual_path(
            "顺时针绕教学楼巡检一圈回门厅",
            run_edge_path=lambda g: {"status": "SUCCEEDED", "planner_model": "claude-sonnet-4-5", "goal": g},
            run_frontier_takeover=lambda *_: (_ for _ in ()).throw(AssertionError("structured cloud plan succeeded; Path 2 must not open")),
        )
        self.assertEqual(p1_res["path_used"], "EDGE_NATIVE_PATH")
        self.assertEqual(p1_res["planner_model"], "claude-sonnet-4-5")

        # 2. Restriction 1 (Hardware Attended ACK): hardware without operator ACK blocks Path-2 open-ended freedom
        hw_unacked_router = DualPathTaskRouter(
            environment="hardware",
            hardware_operator_ack=False,
            policy=TakeoverPolicy(freedom_tier="SANDBOXED_SCRIPT", require_attended_hardware_ack=True),
        )
        hw_denied = hw_unacked_router.execute_dual_path(
            "从异形窄角脱困",
            run_edge_path=lambda _g: {"status": "BLOCKED", "fault_code": "corridor_blocked"},
            run_frontier_takeover=lambda *_: (_ for _ in ()).throw(AssertionError("unattended hardware must not unlock Path 2")),
        )
        self.assertEqual(hw_denied["path_used"], "EDGE_NATIVE_PATH")
        self.assertEqual(hw_denied["routing_decision"]["reason_code"], "takeover_requires_attended_ack")

        # 3. Restriction 2 (FreedomTier == PRIMITIVES_ONLY): blocks script authoring, allows bounded primitives
        prim_turns = iter(
            [
                {
                    "tool": "synthesize_and_run_skill",
                    "thought": "尝试写自由脚本",
                    "skill_name": "try_script",
                    "skill_code": "def run_skill(obs, robot): return 1",
                },
                {
                    "tool": "move_body_delta",
                    "thought": "脚本权限受限，改用受控微步原语后退0.2米",
                    "dx_m": -0.20,
                    "dy_m": 0.0,
                    "dyaw_deg": 0.0,
                },
                {
                    "tool": "complete_takeover",
                    "thought": "受限原语已完成微调",
                    "summary": "在 PRIMITIVES_ONLY 限制下完成恢复",
                },
            ]
        )
        prim_agent = FrontierTakeoverAgent(
            model_url="http://127.0.0.1:8134",
            frontier_model="gpt-astra",
            policy=TakeoverPolicy(freedom_tier="PRIMITIVES_ONLY", max_spatial_radius_m=2.0),
            transport=lambda *_: {"message": {"content": json.dumps(next(prim_turns), ensure_ascii=False)}},
        )
        prim_out = prim_agent.run_takeover(
            task_id="task-prim-only-01",
            goal_text="微步调整对准",
            edge_failure_context={"fault_code": "corridor_blocked"},
            sense_fn=lambda: {"x_m": 0.0, "y_m": 0.0},
            dispatch_primitive=lambda c: {"outcome": "COMPLETED_AND_SETTLED", "primitive": c["primitive"]},
            safe_hold_fn=lambda: None,
        )
        self.assertEqual(prim_out.status, "SUCCEEDED")
        self.assertEqual(prim_out.trace[0]["feedback"]["policy_denied"], "SKILL_SYNTHESIS_FORBIDDEN_BY_POLICY")
        self.assertEqual(prim_out.synthesized_skills, [])

        # 4. Restriction 3 & 4 (Spatial Geofence + Consecutive Veto Circuit Breaker)
        geofenced_session = FrontierDirectControlSession(
            self.lingao_manifest,
            tick_hz=20.0,
            max_spatial_radius_m=1.0,
            max_consecutive_vetoes=3,
        )
        lease = geofenced_session.acquire_lease(actor="frontier.claude-opus-4-6")
        geofenced_session.set_geofence((0.0, 0.0), radius_m=1.0)

        # Robot already at x=0.99m (border of 1.0m tether) trying to drive outward (+x) 3 times ->
        # 3x SHIELD_VETO_GEOFENCE trips circuit breaker and revokes lease!
        for i in range(3):
            rec = geofenced_session.execute_primitive(
                {"primitive": "BOUNDED_TWIST_PULSE", "reason": "wander_outward", "linear_x_mps": 0.22, "duration_ms": 400},
                lease_id=lease,
                operation_id=f"geo-op-{i + 1}",
                read_telemetry=lambda: TelemetrySample(
                    stamp_ns=1_000_000_000,
                    monotonic_s=200.0,
                    x_m=0.99,
                    y_m=0.0,
                    z_m=0.0,
                    yaw_rad=0.0,
                    linear_speed_mps=0.0,
                    angular_speed_radps=0.0,
                    min_perimeter_range_m=5.0,
                ),
                apply_actuation=lambda _a: None,
                clock=lambda: 200.0,
            )
            self.assertEqual(rec.outcome, "SHIELD_VETO_GEOFENCE")

        self.assertTrue(geofenced_session.circuit_breaker_tripped)
        self.assertIsNone(geofenced_session.active_lease_id)

        # 4th attempt immediately rejected by tripped circuit breaker
        cb_rec = geofenced_session.execute_primitive(
            {"primitive": "BOUNDED_TWIST_PULSE", "reason": "after_trip", "linear_x_mps": 0.10, "duration_ms": 200},
            lease_id=lease,
            operation_id="geo-op-4",
            read_telemetry=lambda: TelemetrySample(
                stamp_ns=1_000_000_000,
                monotonic_s=200.0,
                x_m=0.99,
                y_m=0.0,
                z_m=0.0,
                yaw_rad=0.0,
                linear_speed_mps=0.0,
                angular_speed_radps=0.0,
                min_perimeter_range_m=5.0,
            ),
            apply_actuation=lambda _a: None,
            clock=lambda: 200.0,
        )
        self.assertEqual(cb_rec.outcome, "CIRCUIT_BREAKER_TRIPPED")


if __name__ == "__main__":
    unittest.main()
