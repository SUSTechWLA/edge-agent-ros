"""SDD-100 AC-1..AC-6: Staged resumable skills, compact outcomes, offline consolidation & site overlays."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

import skill_workflows  # noqa: E402
from edge_contracts import skill_workflow as contract  # noqa: E402
from sessions_plugin import projection  # noqa: E402
from skill_consolidator import (  # noqa: E402
    ConsolidationError,
    evaluate_consolidation_gate,
    extract_recurring_patterns,
    publish_approved_skill,
    rollback_published_skill,
    run_stage_microbenchmark,
    synthesize_staged_skill_candidate,
)


def _sample_staged_skill():
    return contract.validate_skill({
        "schema_version": 2,
        "id": "field_recharge_detour",
        "version": "1.0.0",
        "name": "外场充电改道阶段化技能",
        "description": "预检电量与走廊可达性、执行航段导航与停稳见证，并在局部暂态受阻或歧义时有界恢复或单次求教。",
        "workflow_kind": "staged_workflow",
        "goals": ["field_recharge_detour"],
        "atomic_tools": ["preview_route", "clear_local_costmap", "navigate_survey_place", "read_stop_witness"],
        "site_thresholds": {"min_reserve_pct": 15.0, "max_sigma_m": 0.25},
        "stages": [
            {
                "stage_id": "dry_run_preview",
                "primitive": "preview_route",
                "effect": "read",
                "precheck": {
                    "predicates": [
                        {"metric": "odom_fresh", "op": "truthy"},
                        {"metric": "projected_soc_pct", "op": "ge", "value": "$threshold.min_reserve_pct"},
                    ],
                    "refusal_code": "skill.battery_or_odom_precheck_refused",
                },
                "verifier": {
                    "predicates": [{"metric": "metrics.corridor_clear", "op": "truthy"}],
                    "failure_code": "skill.corridor_unreachable",
                },
                "suspend_for_decision": {
                    "trigger": [{"metric": "ambiguous_signage", "op": "truthy"}],
                    "decision_field": "chosen_bay",
                    "allowed_options": ["BAY_ALPHA", "BAY_BETA"],
                    "fallback_verdict": "refused",
                    "fallback_code": "skill.signage_decision_unavailable",
                },
            },
            {
                "stage_id": "execute_navigation",
                "primitive": "navigate_survey_place",
                "effect": "actuation",
                "verifier": {
                    "predicates": [{"metric": "metrics.witness_arrived", "op": "truthy"}],
                    "failure_code": "skill.stop_witness_unverified",
                },
                "local_recovery": {
                    "tool": "clear_local_costmap",
                    "args": {"radius_m": 3.0},
                    "max_retries": 2,
                },
            },
            {
                "stage_id": "confirm_witness",
                "primitive": "read_stop_witness",
                "effect": "read",
                "verifier": {
                    "predicates": [{"metric": "metrics.quiet_samples", "op": "ge", "value": 3}],
                    "failure_code": "skill.quiet_samples_insufficient",
                },
            },
        ],
    }, source_name="fixture:field_recharge_detour")


class Sdd100SkillConsolidationTests(unittest.TestCase):
    def test_ac1_staged_workflow_precheck_and_bounded_recovery(self):
        skill = _sample_staged_skill()

        # 1. Precheck failure -> verdict='refused', motion_started=False, 0 LLM calls
        calls = []
        out_ref = contract.execute_staged_skill(
            skill,
            invoke_primitive=lambda tool, args, meta: calls.append(tool) or {"ok": True},
            read_context=lambda idx, sid, dec: {"odom_fresh": True, "projected_soc_pct": 14.0},
        )
        self.assertEqual(out_ref["verdict"], "refused")
        self.assertFalse(out_ref["motion_started"])
        self.assertEqual(out_ref["boundary_code"], "skill.battery_or_odom_precheck_refused")
        self.assertEqual(out_ref["llm_calls"], 0)
        self.assertEqual(calls, [])

        # 2. Transient blockage at stage 1 healed by bounded 0-LLM local_recovery (attempt 1 succeeds)
        nav_attempts = {"n": 0, "recoveries": 0}

        def invoke_transient(tool, args, meta):
            if tool == "preview_route":
                return {"ok": True, "metrics": {"corridor_clear": True}}
            if tool == "clear_local_costmap":
                nav_attempts["recoveries"] += 1
                return {"ok": True}
            if tool == "navigate_survey_place":
                nav_attempts["n"] += 1
                return {"ok": True, "metrics": {"witness_arrived": nav_attempts["n"] >= 2}}
            if tool == "read_stop_witness":
                return {"ok": True, "metrics": {"quiet_samples": 3}}
            raise AssertionError(tool)

        out_ok = contract.execute_staged_skill(
            skill,
            invoke_primitive=invoke_transient,
            read_context=lambda idx, sid, dec: {"odom_fresh": True, "projected_soc_pct": 18.0, "ambiguous_signage": False},
        )
        self.assertEqual(out_ok["verdict"], "ok")
        self.assertTrue(out_ok["motion_started"])
        self.assertEqual(out_ok["recovery_attempts"], 1)
        self.assertEqual(out_ok["llm_calls"], 0)
        self.assertEqual(nav_attempts["recoveries"], 1)

        # 3. Exhausted retries -> verdict='failed', exact stage_index=1
        out_fail = contract.execute_staged_skill(
            skill,
            invoke_primitive=lambda tool, args, meta: (
                {"ok": True, "metrics": {"corridor_clear": True}}
                if tool == "preview_route"
                else {"ok": True, "metrics": {"witness_arrived": False}}
            ),
            read_context=lambda idx, sid, dec: {"odom_fresh": True, "projected_soc_pct": 18.0, "ambiguous_signage": False},
        )
        self.assertEqual(out_fail["verdict"], "failed")
        self.assertEqual(out_fail["stage_index"], 1)
        self.assertEqual(out_fail["stage_id"], "execute_navigation")
        self.assertEqual(out_fail["boundary_code"], "skill.stop_witness_unverified")
        self.assertEqual(out_fail["recovery_attempts"], 2)
        self.assertEqual(out_fail["llm_calls"], 0)

    def test_ac2_resumable_suspend_for_decision_and_fallback(self):
        skill = _sample_staged_skill()
        invoked_args = []

        def invoke_ok(tool, args, meta):
            invoked_args.append((tool, dict(args)))
            if tool == "preview_route":
                return {"ok": True, "metrics": {"corridor_clear": True}}
            if tool == "navigate_survey_place":
                return {"ok": True, "metrics": {"witness_arrived": True}}
            return {"ok": True, "metrics": {"quiet_samples": 3}}

        ambig_ctx = lambda idx, sid, dec: {"odom_fresh": True, "projected_soc_pct": 19.0, "ambiguous_signage": True}

        # 1. Without callback -> returns suspended checkpoint with zero motion
        susp = contract.execute_staged_skill(skill, invoke_primitive=invoke_ok, read_context=ambig_ctx, map_revision="rev-7")
        self.assertEqual(susp["verdict"], "suspended")
        self.assertFalse(susp["motion_started"])
        self.assertEqual(susp["checkpoint"]["map_revision"], "rev-7")

        # 2. Resuming after map revision changed -> refused with zero motion!
        stale_res = contract.execute_staged_skill(
            skill, invoke_primitive=invoke_ok, read_context=ambig_ctx,
            initial_checkpoint=susp["checkpoint"], map_revision="rev-8",
        )
        self.assertEqual(stale_res["verdict"], "refused")
        self.assertEqual(stale_res["boundary_code"], "map_revision_changed")

        # 3. Single bounded LLM choice -> exactly 1 LLM call, then 0-LLM completion
        out_resumed = contract.execute_staged_skill(
            skill, invoke_primitive=invoke_ok, read_context=ambig_ctx,
            decision_callback=lambda ckpt, ctx: "BAY_BETA",
        )
        self.assertEqual(out_resumed["verdict"], "ok")
        self.assertEqual(out_resumed["llm_calls"], 1)
        self.assertEqual(out_resumed["key_metrics"]["dry_run_preview.decision"], "BAY_BETA")
        self.assertIn(("navigate_survey_place", {"chosen_bay": "BAY_BETA"}), invoked_args)

        # 4. Out-of-schema LLM output or offline exception -> deterministic fallback with zero motion
        for bad_cb in (lambda ckpt, ctx: "HALLUCINATED_BAY", lambda ckpt, ctx: (_ for _ in ()).throw(TimeoutError("offline"))):
            invoked_args.clear()
            out_fb = contract.execute_staged_skill(
                skill, invoke_primitive=invoke_ok, read_context=ambig_ctx, decision_callback=bad_cb,
            )
            self.assertEqual(out_fb["verdict"], "refused")
            self.assertFalse(out_fb["motion_started"])
            self.assertEqual(out_fb["boundary_code"], "skill.signage_decision_unavailable")
            self.assertEqual(out_fb["llm_calls"], 1)
            self.assertEqual(invoked_args, [])

    def test_ac3_compact_outcome_and_session_projection(self):
        events = [
            {"seq": 1, "event_id": "e1", "utc": "2026-12-10T01:00:00Z", "source": "mission_agent/tasks",
             "module": "agent", "source_id": "agent", "level": "info", "kind": "agent.accepted",
             "code": None, "operation_id": "op-1", "detail": "accepted", "data": {}},
            {"seq": 2, "event_id": "e2", "utc": "2026-12-10T01:00:01Z", "source": "mission_agent/tasks",
             "module": "agent", "source_id": "agent", "level": "warn", "kind": "agent.blocked",
             "code": "map_revision_changed", "operation_id": "op-1", "detail": "revision changed before dispatch", "data": {}},
        ]
        ctx = {
            "scope": {"task_id": "t-refused", "trace_id": "tr-1"},
            "task": {
                "id": "t-refused", "text": "前往充电桩", "state": "BLOCKED", "detail": "revision changed",
                "created": "2026-12-10T01:00:00Z", "updated": "2026-12-10T01:00:01Z", "provider": "skill/nav@1.0",
                "steps": [{"tool": "navigate_survey_place", "status": "BLOCKED", "effect": "actuation"}],
            },
            "related_tasks": [], "related_tasks_has_more": False, "notes": [],
        }
        doc = projection.project(ctx, events, {"archived_events": 2, "through_seq": 2, "truncated": False, "notes": []})
        eo = doc["execution_outcome"]
        self.assertEqual(eo["schema"], "edge.skill_outcome.v1")
        self.assertEqual(eo["verdict"], "refused")
        self.assertFalse(eo["motion_started"])
        self.assertEqual(eo["stage_index"], 0)
        self.assertEqual(eo["boundary_code"], "map_revision_changed")

        # Post-motion failure exposes motion_started=True and exact failed stage_index=1
        events_post = list(events) + [
            {"seq": 3, "event_id": "e3", "utc": "2026-12-10T01:00:05Z", "source": "edge_gateway",
             "module": "gateway", "source_id": "gw", "level": "warn", "kind": "action.braking",
             "code": "navigation.path_blocked", "operation_id": "op-1", "detail": "blocked",
             "data": {"front_range_m": 0.42}, "repeats": 1},
        ]
        ctx["task"]["state"] = "RECOVERY_REQUIRED"
        ctx["task"]["steps"] = [
            {"tool": "preview_route", "status": "SUCCEEDED", "effect": "read"},
            {"tool": "navigate_survey_place", "status": "RECOVERY_REQUIRED", "effect": "actuation"},
        ]
        doc2 = projection.project(ctx, events_post, {"archived_events": 3, "through_seq": 3, "truncated": False, "notes": []})
        self.assertEqual(doc2["execution_outcome"]["verdict"], "failed")
        self.assertTrue(doc2["execution_outcome"]["motion_started"])
        self.assertEqual(doc2["execution_outcome"]["stage_index"], 1)
        self.assertEqual(doc2["execution_outcome"]["key_metrics"]["front_range_m"], 0.42)

    def test_ac4_offline_consolidator_dual_gate_and_atomic_publish(self):
        traces = [
            {
                "task_id": f"t-{i}", "status": "SUCCEEDED", "witness_verified": True, "llm_calls": 3,
                "steps": [
                    {"tool": "preview_route", "effect": "read", "args": {"target": "GATE-E"}},
                    {"tool": "navigate_survey_place", "effect": "actuation", "args": {"place": "CH-01"}},
                    {"tool": "read_stop_witness", "effect": "read", "args": {}},
                ],
            }
            for i in range(3)
        ] + [
            # Unverified trace must be ignored by pattern miner
            {
                "task_id": "t-unverified", "status": "SUCCEEDED", "witness_verified": False, "llm_calls": 3,
                "steps": [{"tool": "bad_a", "effect": "read"}, {"tool": "bad_b", "effect": "read"}],
            },
        ]
        patterns = extract_recurring_patterns(traces, min_support=2)
        self.assertEqual(len(patterns), 1)
        self.assertEqual(patterns[0]["support_count"], 3)
        # Hardcoded facility literals must be parameterized out!
        self.assertEqual(patterns[0]["steps"][0]["args"]["target"], "$arg.target")
        self.assertEqual(patterns[0]["steps"][1]["args"]["place"], "$arg.place")

        cand = synthesize_staged_skill_candidate(
            patterns[0],
            skill_id="consolidated_field_nav",
            version="1.0.0",
            prechecks={patterns[0]["steps"][0]["stage_id"]: {
                "predicates": [{"metric": "odom_fresh", "op": "truthy"}],
                "refusal_code": "skill.odom_stale",
            }},
        )
        self.assertEqual(cand["schema_version"], 2)
        self.assertEqual(cand["consolidation_provenance"]["support_count"], 3)

        # Negative-transfer candidate (higher overall SR, but regresses one category) MUST be rejected!
        base_rep = {
            "overall_pass_rate": 0.75, "mean_llm_calls": 3.0, "mean_context_bytes": 4000.0,
            "by_category": {"nominal": {"pass_rate": 1.0}, "blocked": {"pass_rate": 0.5}},
        }
        neg_transfer_rep = {
            "overall_pass_rate": 0.85, "mean_llm_calls": 0.0, "mean_context_bytes": 400.0,
            "by_category": {"nominal": {"pass_rate": 0.9}, "blocked": {"pass_rate": 0.8}},
        }
        rej = evaluate_consolidation_gate(base_rep, neg_transfer_rep, cand)
        self.assertFalse(rej["admitted"])
        self.assertTrue(any("category_regression:nominal" in r for r in rej["reasons"]))

        # Non-regressing, cost-reducing candidate passes dual gate & publishes atomically
        good_rep = run_stage_microbenchmark(cand, [
            {
                "id": "s-nom", "category": "nominal", "expected_verdict": "ok",
                "read_context": lambda i, sid, d: {"odom_fresh": True},
                "invoke": lambda tool, args, meta: {"ok": True, "metrics": {"err_m": 0.04}},
            },
            {
                "id": "s-blk", "category": "blocked", "expected_verdict": "refused",
                "expected_boundary_code": "skill.odom_stale", "expected_motion_started": False,
                "read_context": lambda i, sid, d: {"odom_fresh": False},
                "invoke": lambda tool, args, meta: {"ok": True},
            },
        ])
        self.assertEqual(good_rep["overall_pass_rate"], 1.0)
        gate_ok = evaluate_consolidation_gate(base_rep, good_rep, cand)
        self.assertTrue(gate_ok["admitted"])
        self.assertEqual(gate_ok["llm_call_reduction_pct"], 100.0)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td) / "skills"
            bdir = Path(td) / "backup"
            with self.assertRaises(ConsolidationError):
                publish_approved_skill(cand, gate_receipt=gate_ok, approval_digest="wrong", target_dir=tdir)
            pub = publish_approved_skill(cand, gate_receipt=gate_ok, approval_digest=cand["digest"], target_dir=tdir, backup_dir=bdir)
            self.assertTrue(pub["published"])
            loaded, errs = skill_workflows.load_skills(directory=tdir)
            self.assertEqual(errs, [])
            self.assertEqual([s["id"] for s in loaded], ["consolidated_field_nav"])

            rb = rollback_published_skill("consolidated_field_nav", target_dir=tdir, backup_dir=bdir)
            self.assertTrue(rb["rolled_back"])
            self.assertEqual(rb["action"], "removed_net_new")
            self.assertEqual(skill_workflows.load_skills(directory=tdir)[0], [])

    def test_ac5_frozen_core_site_overlay_and_safety_immutability(self):
        core = [_sample_staged_skill()]
        core_dig = contract.core_library_digest(core)

        # Site B raises reserve_pct from 15.0 to 20.0 without touching core library code
        site_b = {
            "schema": contract.SITE_POLICY_SCHEMA,
            "site_id": "industrial_yard_b",
            "version": "1.0.0",
            "core_library_digest": core_dig,
            "work_order_thresholds": {"min_reserve_pct": 20.0},
        }
        adapted, actual_dig = contract.apply_site_policy_overlay(core, site_b)
        self.assertEqual(actual_dig, core_dig)
        self.assertEqual(adapted[0]["core_digest"], core[0]["digest"])
        self.assertEqual(adapted[0]["site_thresholds"]["min_reserve_pct"], 20.0)

        # 18% projected SOC passes on Core (15% reserve) but is refused on Site B (20% reserve)!
        ctx_18 = lambda idx, sid, dec: {"odom_fresh": True, "projected_soc_pct": 18.0, "ambiguous_signage": False}
        invoke_ok = lambda tool, args, meta: {"ok": True, "metrics": {"corridor_clear": True, "witness_arrived": True, "quiet_samples": 3}}
        self.assertEqual(contract.execute_staged_skill(core[0], invoke_primitive=invoke_ok, read_context=ctx_18)["verdict"], "ok")
        out_b = contract.execute_staged_skill(adapted[0], invoke_primitive=invoke_ok, read_context=ctx_18)
        self.assertEqual(out_b["verdict"], "refused")
        self.assertFalse(out_b["motion_started"])

        # Adversarial overlays attempting to weaken Tier-0/1 safety invariants MUST raise SitePolicyViolation
        for bad_key in ("watchdog_s", "geofence_veto", "require_stop_witness", "bypass_precheck", "min_steppable_override"):
            bad_overlay = {
                "schema": contract.SITE_POLICY_SCHEMA,
                "site_id": "unsafe_site",
                "core_library_digest": core_dig,
                "work_order_thresholds": {bad_key: False},
            }
            with self.assertRaises(contract.SitePolicyViolation):
                contract.apply_site_policy_overlay(core, bad_overlay)

        # Core digest mismatch also rejected
        stale_overlay = {
            "schema": contract.SITE_POLICY_SCHEMA,
            "site_id": "stale_site",
            "core_library_digest": "0" * 64,
            "work_order_thresholds": {"min_reserve_pct": 16.0},
        }
        with self.assertRaises(contract.SitePolicyViolation):
            contract.apply_site_policy_overlay(core, stale_overlay)


if __name__ == "__main__":
    unittest.main()
