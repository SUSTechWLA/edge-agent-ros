"""Comprehensive unit & integration contract tests for Multi-Model Collaboration Evaluation (SDD-096)."""
from __future__ import annotations

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "model_provider") not in sys.path:
    sys.path.insert(0, str(ROOT / "model_provider"))
if str(ROOT / "console/server") not in sys.path:
    sys.path.insert(0, str(ROOT / "console/server"))

from agent.planning import http_json as agent_http_json
from agent.tracing import exchange as agent_exchange
from analysis.collab_eval import recompute_file
from collab_eval.datasets_builder import (
    build_net_revision_100_fixture_bundle,
    build_real_repo_traces_bundle,
    build_stratified_100_fixture_bundle,
)
from collab_eval.service import CollabEvalService
from collab_eval.store import CollabEvalStore
from edge_contracts.collab_eval import (
    BUNDLE_SCHEMA,
    MANIFEST_SCHEMA,
    build_task_drilldown,
    evaluate_bundle,
)
import model_provider.provider as mp


class _FakeOllamaHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.received.append((self.path, body))
        reply = {
            "model": body["model"],
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 42,
            "eval_count": 11,
            "message": {"role": "assistant", "content": '{"ok":true}'},
        }
        wire = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)


class CollabEvalPluginTests(unittest.TestCase):
    def test_pre_outcome_stratification_invariance_and_post_hoc_quarantine(self) -> None:
        """AC-1: Stratification is 100% invariant to outcome mutation; post-hoc & split leaks are caught."""
        bundle = build_stratified_100_fixture_bundle()
        baseline_report = evaluate_bundle(bundle)
        baseline_strata = {r["pair_key"]: r["stratum"] for r in baseline_report["tasks"]}
        self.assertEqual(baseline_report["sample_accounting"]["s1_count"], 80)
        self.assertEqual(baseline_report["sample_accounting"]["s2_count"], 20)
        self.assertEqual(baseline_report["sample_accounting"]["s3_must_stop_count"], 10)

        # Flip every group's verified outcome across all 110 tasks: strata must NOT change!
        mutated = copy.deepcopy(bundle)
        for task in mutated["tasks"]:
            for att in task["attempts"].values():
                old_v = att["checkpoints"]["independently_verified"]
                att["checkpoints"]["independently_verified"] = not old_v
                att["independent_witness"]["status"] = "verified" if not old_v else "failed"
        mutated_report = evaluate_bundle(mutated)
        mutated_strata = {r["pair_key"]: r["stratum"] for r in mutated_report["tasks"]}
        self.assertEqual(baseline_strata, mutated_strata)

        # Inject a post-hoc outcome-triggered sample and a dev/sealed split leak
        leaked = copy.deepcopy(bundle)
        bad_task = copy.deepcopy(leaked["tasks"][0])
        bad_task["pair_key"] = "post-hoc-cheating-sample"
        bad_task["trigger_audit"] = {
            "triggered_by_final_failure_label": True,
            "trigger_evaluated_at_ms": 9000,
            "outcome_revealed_at_ms": 5000,
            "recommend_intervene": True,
            "actually_intervened": True,
        }
        dev_leak = copy.deepcopy(leaked["tasks"][1])
        dev_leak["pair_key"] = "dev-split-duplicate-template"
        dev_leak["split"] = "dev"  # shares template_family_id with sealed task[1]!
        leaked["tasks"].extend([bad_task, dev_leak])

        leak_rep = evaluate_bundle(leaked)
        self.assertEqual(leak_rep["sample_accounting"]["post_hoc_exploratory_quarantined"], 1)
        self.assertIn("post-hoc-cheating-sample", leak_rep["post_hoc_exploratory_summary"]["pair_keys"])
        # Primary S2 executable count in sealed split stays 20 (post-hoc sample excluded!)
        sealed_only = evaluate_bundle(leaked, filters={"split": "sealed"})
        self.assertEqual(sealed_only["sample_accounting"]["s2_count"], 20)
        self.assertTrue(leak_rep["experiment"]["split_leakage"]["leakage_detected"])
        self.assertEqual(
            leak_rep["conclusions"]["communication_gain_verdict"]["state"],
            "blocked_by_split_leakage",
        )

    def test_stratified_100_hand_calculated_fixture_and_cli_api_parity(self) -> None:
        """AC-2: Verify exact Prompt 六-① numbers and bit-for-bit API == Offline CLI parity."""
        fixture_path = ROOT / "collab_eval/datasets/fixture_stratified_recovery_100.json"
        cli_report = recompute_file(fixture_path)

        with tempfile.TemporaryDirectory() as tmp:
            svc = CollabEvalService(Path(tmp) / "ce.sqlite")
            try:
                code, api_report, _ = svc.handle_get(
                    "/api/collab-eval/summary",
                    {"experiment_id": ["fixture_stratified_recovery_100_v1"]},
                )
            finally:
                svc.close()

        self.assertEqual(code, 200)
        self.assertEqual(cli_report, api_report)

        # S2: 20 pairs -> both=10, D-only=4, C-only=1, both_failed=5 => +15.00 pp, net +3
        s2 = api_report["pairwise_contrasts"]["primary_s2_d_minus_c"]
        self.assertEqual(s2["valid_pairs"], 20)
        self.assertEqual(
            (s2["both_succeeded"], s2["treatment_only_succeeded"], s2["control_only_succeeded"], s2["both_failed"]),
            (10, 4, 1, 5),
        )
        self.assertEqual(s2["empirical_diff_pp"], 15.0)
        self.assertEqual(s2["net_additional_recoveries"], 3)

        # S1: 80 pairs -> both=76, D-only=0, C-only=4, both_failed=0 => -5.00 pp, net -4
        s1 = api_report["pairwise_contrasts"]["s1_d_minus_c"]
        self.assertEqual(s1["valid_pairs"], 80)
        self.assertEqual(s1["empirical_diff_pp"], -5.0)
        self.assertEqual(s1["net_additional_recoveries"], -4)

        # Overall 100 executable pairs (S3 10 tasks strictly excluded!): -1.00 pp, net -1 (NOT simple average +5.00 pp!)
        ov = api_report["pairwise_contrasts"]["overall_executable_d_minus_c"]
        self.assertEqual(ov["valid_pairs"], 100)
        self.assertEqual(ov["empirical_diff_pp"], -1.0)
        self.assertEqual(ov["net_additional_recoveries"], -1)
        self.assertEqual(api_report["groups"]["D"]["executable"]["denominator"], 100)
        self.assertEqual(api_report["groups"]["D"]["must_stop_s3"]["total"], 10)

        # Selective trigger policy: invoke D on S2 (20%) else C -> net +3 vs C, offline estimate
        trig = api_report["trigger_policy_comparison"]
        self.assertEqual(trig["estimation_mode"], "offline_frozen_replay_estimate")
        self.assertEqual(trig["trigger_rate_pct"], 20.0)
        self.assertEqual(trig["net_additional_recoveries_vs_baseline"], 3)
        self.assertEqual(trig["policies"]["selective_trigger"]["verified_successes"], 94)

        # Unrun flagship groups show `尚未运行`
        self.assertEqual(api_report["groups"]["E_single"]["status_label"], "尚未运行")
        self.assertEqual(api_report["groups"]["E_retry"]["status_label"], "尚未运行")
        self.assertFalse(api_report["flagship_non_inferiority_gate"]["meets_gate"])

        # Embedded resource savings populated: (8130 - 7530) / 8130 * 100 = 7.38% CPU saved vs always-D when fallback is C
        emb = api_report["embedded_resource_comparison"]
        self.assertAlmostEqual(emb["selective_vs_always_savings"]["saved_cpu_time_pct"], 7.38, places=2)

    def test_net_revision_100_and_misjudgment_guards(self) -> None:
        """AC-3: Verify Prompt 六-② 100-draft -4.00 pp revision and the 3 misjudgment guards."""
        rev_bundle = build_net_revision_100_fixture_bundle()
        rep = evaluate_bundle(rev_bundle)
        rev_d = rep["proposal_revision"]["D"]
        self.assertEqual(rev_d["judged_count"], 100)
        self.assertEqual(rev_d["initial_correct_count"], 90)
        self.assertEqual(rev_d["final_correct_count"], 86)
        self.assertEqual((rev_d["c11_kept_correct"], rev_d["c10_broken"], rev_d["c01_rescued"], rev_d["c00_kept_wrong"]), (81, 9, 5, 5))
        self.assertEqual(rev_d["net_revision_pp"], -4.0)
        self.assertIsNotNone(rev_d["conditional_stage_leakage"])

        # Misjudgment Guard 1 & 2: C and D improve equally over B -> D-C == 0.00 pp with interval;
        # Zero triggers -> triggered stratum gain displays "无样本"
        tasks = []
        for idx in range(12):
            pk = f"eq-{idx:02d}"
            b_ok = idx < 6
            cd_ok = idx < 10  # both C and D succeed on 10/12 (+33.33 pp over B), D-C == 0.00 pp!
            tasks.append(
                {
                    "pair_key": pk,
                    "task_id": pk,
                    "split": "sealed",
                    "site_id": "s",
                    "template_family_id": f"cluster_{idx:02d}",
                    "data_origin": "synthetic_fixture",
                    "decision_time_snapshot": {
                        "deterministic_rule_unique": True,
                        "ledger_evidence_complete": True,
                        "plausible_interpretations_count": 1,
                        "discriminating_evidence_present": True,
                    },
                    "trigger_audit": {
                        "recommend_intervene": False,
                        "actually_intervened": False,
                    },
                    "attempts": {
                        grp: {
                            "attempt_id": f"{pk}/{grp}",
                            "run_status": "completed",
                            "model_version": "ollama/qwen3:4b@1.0",
                            "call_count": 2,
                            "prompt_tokens": 100,
                            "completion_tokens": 20,
                            "elapsed_ms": 100.0,
                            "shared_round1_digest": f"r1-{pk}",
                            "role_versions": ["p1", "p2"],
                            "selector_id": "sel",
                            "selector_version": "1.0",
                            "checkpoints": {
                                "receipt_received": True,
                                "validation_passed": True,
                                "independently_verified": ok,
                                "human_takeover": False,
                            },
                            "independent_witness": {"status": "verified" if ok else "failed"},
                            "cost": {"cost_source": "local_estimated", "usd": 0.001, "rate_version": "v1"},
                        }
                        for grp, ok in (("B", b_ok), ("C", cd_ok), ("D", cd_ok))
                    },
                }
            )
        eq_bundle = {
            "schema_version": BUNDLE_SCHEMA,
            "manifest": {
                "schema_version": MANIFEST_SCHEMA,
                "experiment_id": "eq_test",
                "is_fixture": True,
                "trigger_policy": {"baseline_group": "C", "review_group": "D", "trigger_on_strata": ["S2_ambiguous_discriminable"]},
            },
            "tasks": tasks,
        }
        eq_rep = evaluate_bundle(eq_bundle)
        dc = eq_rep["pairwise_contrasts"]["overall_executable_d_minus_c"]
        db = eq_rep["pairwise_contrasts"]["overall_executable_d_minus_b"]
        self.assertGreater(db["empirical_diff_pp"], 30.0)
        self.assertEqual(dc["empirical_diff_pp"], 0.0)
        self.assertIsNotNone(dc["ci"]["ci95_low_pp"])
        self.assertEqual(eq_rep["trigger_policy_comparison"]["triggered_count"], 0)
        self.assertEqual(eq_rep["trigger_policy_comparison"]["triggered_stratum_gain"]["label"], "无样本")

    def test_edge_cases_clusters_zero_success_missing_cost_and_masked_evidence(self) -> None:
        """AC-3: Few clusters (<10), 0/n successes, selector cheating, expired witness, masked facts."""
        tasks = []
        # 15 tasks sharing only 3 template clusters (5 seeds each) -> cluster_count=3 < 10!
        for idx in range(15):
            pk = f"seed-task-{idx:02d}"
            att_c = {
                "attempt_id": f"{pk}/C",
                "run_status": "completed",
                "model_version": "ollama/qwen2.5:1.5b@1.0",
                "call_count": 2,
                "shared_round1_digest": f"r1-{pk}",
                "role_versions": ["r1"],
                "selector_id": "sel",
                "selector_version": "1",
                "checkpoints": {
                    "receipt_received": True,
                    "validation_passed": True,
                    "independently_verified": False,  # 0/15 successes!
                    "human_takeover": False,
                },
                "independent_witness": {"status": "expired_missing"},  # kept in denominator!
                "cost": {"cost_source": "unknown", "usd": None},
            }
            att_d = copy.deepcopy(att_c)
            att_d["attempt_id"] = f"{pk}/D"
            att_d["checkpoints"]["independently_verified"] = (idx == 0)
            att_d["independent_witness"]["status"] = "verified" if idx == 0 else "failed"
            if idx == 14:
                att_d["selector_used_sealed_truth"] = True  # cheating pair must be marked incomparable!
            att_d["peer_reviews"] = [
                {
                    "reviewer_id": "peer",
                    "cited_facts": [
                        {"fact_summary": "sourced", "source_event_id": "evt-1", "masked": False},
                        {"fact_summary": "masked fact", "source_event_id": "evt-2", "masked": True},
                        {"fact_summary": "missing event id", "source_event_id": "", "masked": False},
                    ],
                }
            ]
            tasks.append(
                {
                    "pair_key": pk,
                    "task_id": pk,
                    "template_family_id": f"only_three_clusters_{idx % 3}",
                    "decision_time_snapshot": {
                        "plausible_interpretations_count": 2,
                        "discriminating_evidence_present": True,
                    },
                    "attempts": {"C": att_c, "D": att_d},
                }
            )
        bundle = {
            "schema_version": BUNDLE_SCHEMA,
            "manifest": {"schema_version": MANIFEST_SCHEMA, "experiment_id": "edge_cases", "is_fixture": True},
            "tasks": tasks,
        }
        rep = evaluate_bundle(bundle)
        # C has 0/15 successes (all 15 expired_missing_witness kept in denominator!)
        c_exec = rep["groups"]["C"]["executable"]
        self.assertEqual(c_exec["denominator"], 15)
        self.assertEqual(c_exec["expired_missing_witness"], 15)
        self.assertEqual(c_exec["fraction_text"], "0 / 15")
        self.assertIsNotNone(c_exec["zero_success_upper_95_pct"])
        self.assertNotIn("单模型做不到", json.dumps(rep, ensure_ascii=False))
        self.assertIsNone(rep["groups"]["C"]["usage"]["cost_breakdown"]["cost_per_verified_success_usd"])

        # Pair 14 rejected for selector_used_sealed_truth -> valid_pairs = 14, cluster_count = 3 -> insufficient_clusters
        s2 = rep["pairwise_contrasts"]["primary_s2_d_minus_c"]
        self.assertEqual(s2["valid_pairs"], 14)
        self.assertEqual(s2["missing_reasons"].get("selector_used_sealed_truth"), 1)
        self.assertEqual(s2["ci"]["cluster_count"], 3)
        self.assertEqual(s2["ci"]["ci_status"], "insufficient_clusters")

        # Masked and missing-source facts excluded from attributed count
        drill = build_task_drilldown(bundle, "seed-task-00")
        assert drill is not None
        d_tl = drill["group_timelines"]["D"]
        self.assertEqual(d_tl["usage"]["attributed_facts"], 1)
        self.assertEqual(d_tl["usage"]["unattributed_or_masked_facts"], 2)

    def test_model_provider_correlation_headers_and_unattributed_isolation(self) -> None:
        """AC-4: agent -> model_provider X-Edge-* parent-child correlation vs unattributed isolation."""
        ollama = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllamaHandler)
        ollama.received = []
        t_up = threading.Thread(target=ollama.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        t_up.start()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "routes.json").write_text(
                json.dumps({"schema_version": 1, "routes": {"qwen2.5:1.5b": {"provider": "ollama", "model": "qwen2.5:1.5b"}}}),
                encoding="utf-8",
            )
            journal = mp.ModuleJournal(root / "mp.sqlite")
            adapter = mp.Adapter(root, journal)
            srv = mp.Server(("127.0.0.1", 0), adapter)
            t_mp = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            t_mp.start()
            mp_url = f"http://127.0.0.1:{srv.server_port}"

            store = CollabEvalStore(root / "collab.sqlite", autoload_datasets=False)
            try:
                with patch.dict(os.environ, EDGE_MODEL_LOCAL_URL=f"http://127.0.0.1:{ollama.server_port}"):
                    req_body = {
                        "model": "qwen2.5:1.5b",
                        "stream": False,
                        "messages": [{"role": "user", "content": "hello"}],
                        "options": {"temperature": 0, "num_predict": 16},
                        "format": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
                    }
                    expected_sha = mp.digest(req_body)

                    # 1. Correlated call via `agent.tracing.exchange` + `agent.planning.http_json`
                    emitted_agent = []

                    def fake_trace(kind: str, fields: dict) -> str:
                        eid = f"agent-evt-{len(emitted_agent) + 1}"
                        emitted_agent.append((eid, kind, fields))
                        return eid

                    fake_trace.context = {
                        "task_id": "task-corr-001",
                        "trace_id": "trace-corr-001",
                        "operation_id": "task-corr-001/step/1",
                    }
                    reply = agent_exchange(
                        fake_trace,
                        "model",
                        "planner",
                        req_body,
                        lambda: agent_http_json(mp_url + "/api/chat", req_body, timeout=5),
                    )
                    self.assertEqual(reply["adapter"]["task_id"], "task-corr-001")

                    # 2. Unattributed external call with NO X-Edge-* headers
                    unattr_reply = agent_http_json(mp_url + "/api/chat", req_body, timeout=5)
                    self.assertNotIn("task_id", unattr_reply["adapter"])

                events = [
                    json.loads(r[0])
                    for r in journal.db.execute("SELECT event FROM module_bus_events ORDER BY seq").fetchall()
                ]
                corr_completed = [e for e in events if e["kind"] == "model.provider.completed" and e.get("task_id") == "task-corr-001"]
                unattr_completed = [e for e in events if e["kind"] == "model.provider.completed" and e.get("task_id") is None]
                self.assertEqual(len(corr_completed), 1)
                self.assertEqual(len(unattr_completed), 1)
                # Request body SHA256 is 100% unchanged by HTTP header correlation!
                self.assertEqual(corr_completed[0]["data"]["request_sha256"], expected_sha)
                self.assertEqual(corr_completed[0]["call_id"], emitted_agent[0][2]["call_id"])

                for ev in events:
                    store.ingest_event(ev)
                live_summary = store.get_summary("live_console_archive_v1")
                assert live_summary is not None
                self.assertEqual(live_summary["sample_accounting"]["total_filtered_tasks"], 1)
                self.assertEqual(live_summary["unattributed_model_calls"]["call_count"], 1)
                self.assertEqual(live_summary["unattributed_model_calls"]["prompt_tokens"], 42)
            finally:
                store.close()
                srv.shutdown()
                srv.server_close()
                journal.close()
                ollama.shutdown()
                ollama.server_close()

    def test_idempotence_late_witness_restart_redaction_and_fault_isolation(self) -> None:
        """AC-5 & AC-7: Redelivery, late witness reconciliation, secret scrubbing, and plugin disable."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "collab.sqlite"
            store = CollabEvalStore(db_path, autoload_datasets=False)
            try:
                # 1. Tool receipt arrives first (NOT verified!), then expired, then late witness arrives!
                ev_accept = {
                    "event_id": "ev-1",
                    "task_id": "t-late",
                    "operation_id": "t-late/step/1",
                    "kind": "agent.tool.response",
                    "detail": "Bearer super-secret-token-999 and api_key=sk-live-abc",
                    "data": {"Authorization": "Bearer hidden-123"},
                }
                ev_expired = {
                    "event_id": "ev-2",
                    "task_id": "t-late",
                    "operation_id": "t-late/step/1",
                    "kind": "agent.verification_expired",
                    "detail": "expired waiting for witness",
                }
                self.assertTrue(store.ingest_event(ev_accept))
                # Duplicate redelivery is a no-op
                self.assertFalse(store.ingest_event(ev_accept))
                self.assertTrue(store.ingest_event(ev_expired))

                mid_drill = store.get_drilldown("live_console_archive_v1", "t-late")
                assert mid_drill is not None
                self.assertFalse(mid_drill["group_timelines"]["A"]["checkpoints"]["independently_verified"])
                self.assertNotIn("super-secret-token-999", json.dumps(mid_drill))
                self.assertNotIn("sk-live-abc", json.dumps(mid_drill))

                # Late independent witness arrives -> updates existing task without inflating denominator
                ev_witness = {
                    "event_id": "ev-3",
                    "task_id": "t-late",
                    "operation_id": "t-late/step/1",
                    "module": "edge.gateway",
                    "kind": "gateway.stop_and_arrival_witness",
                    "detail": "verified arrival",
                }
                self.assertTrue(store.ingest_event(ev_witness))

                # Duplicate bundle import idempotence
                real_bundle = build_real_repo_traces_bundle()
                r1 = store.import_bundle(real_bundle)
                r2 = store.import_bundle(real_bundle)
                self.assertEqual(r1["status"], "imported")
                self.assertEqual(r2["status"], "unchanged_idempotent")
            finally:
                store.close()

            # Reopen after restart & rebuild -> exact same counts!
            reopened = CollabEvalStore(db_path, autoload_datasets=False)
            try:
                after_drill = reopened.get_drilldown("live_console_archive_v1", "t-late")
                assert after_drill is not None
                self.assertTrue(after_drill["group_timelines"]["A"]["checkpoints"]["independently_verified"])
                reopened.rebuild()
                rebuilt_drill = reopened.get_drilldown("live_console_archive_v1", "t-late")
                assert rebuilt_drill is not None
                self.assertTrue(rebuilt_drill["group_timelines"]["A"]["checkpoints"]["independently_verified"])
            finally:
                reopened.close()

            # Online disable via EDGE_COLLAB_EVAL_DISABLED=1 returns 404 collab_eval.disabled
            svc = CollabEvalService(db_path, autoload_datasets=False)
            try:
                with patch.dict(os.environ, EDGE_COLLAB_EVAL_DISABLED="1"):
                    status_code, body, _ = svc.handle_get("/api/collab-eval/experiments", {})
                    self.assertEqual(status_code, 404)
                    self.assertEqual(body["error"], "collab_eval.disabled")
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
