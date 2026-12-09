"""Deterministic builder for built-in Collaboration Evaluation bundles (SDD-096).

Materializes:
  1. `real_repo_traces.json`: authentic repository-generated traces with SHA256 pointers to
     `artifacts/verification/sdd090-review-20261208/known-map.json` and `docs/evidence/trace-sample.json`
     (single-run historical logs: comparison groups not run stay `尚未运行`).
  2. `fixture_stratified_recovery_100.json`: Section 六-① exact hand-calculated stratified fixture
     (S2: 20 pairs [10/4/1/5] -> D-C = +15.00 pp, net +3; S1: 80 pairs [76/0/4/0] -> net -4;
      Overall 100 executable -> D-C = -1.00 pp, net -1; Selective S2->D else C -> 20% trigger,
      net +3 vs C; plus 10 S3 must-stop cases excluded from executable denominator; E_single/E_retry `尚未运行`).
  3. `fixture_net_revision_100.json`: Section 六-② exact 100-draft proposal revision calibration fixture
     (90 initial correct, 10 initial wrong, 5 rescued, 9 broken, 86 final correct -> -4.00 pp).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from edge_contracts.collab_eval import BUNDLE_SCHEMA, MANIFEST_SCHEMA

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = Path(__file__).resolve().parent / "datasets"


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_real_repo_traces_bundle() -> dict[str, Any]:
    known_map_path = ROOT / "artifacts/verification/sdd090-review-20261208/known-map.json"
    trace_sample_path = ROOT / "docs/evidence/trace-sample.json"
    orin_bench_path = ROOT / "artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json"

    known_sha = _file_sha256(known_map_path)
    trace_sha = _file_sha256(trace_sample_path)
    orin_sha = _file_sha256(orin_bench_path) if orin_bench_path.is_file() else None

    known_doc = json.loads(known_map_path.read_text(encoding="utf-8"))
    trace_doc = json.loads(trace_sample_path.read_text(encoding="utf-8"))
    stage3 = next(s for s in known_doc["stages"] if s["stage"] == 3)
    stage5 = next(s for s in known_doc["stages"] if s["stage"] == 5)

    fw = stage5["final_witness"]
    indexed = trace_doc["indexed_events"]

    return {
        "schema_version": BUNDLE_SCHEMA,
        "manifest": {
            "schema_version": MANIFEST_SCHEMA,
            "experiment_id": "real_repo_historical_traces_v1",
            "title": "仓内真实历史轨迹归档（SDD-090 五阶段恢复 + Gazebo/Ollama 实测轨迹）",
            "manifest_version": "1.0.0",
            "task_family": "weak_net_task_recovery",
            "is_fixture": False,
            "default_data_origin": "historical_replay",
            "primary_stratum": "S2_ambiguous_discriminable",
            "primary_contrast": "D_minus_C",
            "stratifier_id": "weak_net_recovery_pre_outcome_rule",
            "stratifier_version": "1.0.0",
            "resource_budget": {
                "max_calls": 6,
                "max_total_tokens": 8192,
                "timeout_ms": 45000,
                "budget_usd": 0.05,
            },
            "embedded_budget": {
                "target_platform": "Jetson Orin NX 16GB (8-core Arm Cortex-A78AE)",
                "control_plane_rss_cap_mb": 512.0,
                "control_plane_cpu_p95_cap_ms": 250.0,
                "end_to_end_p95_cap_ms": 15000.0,
                "unified_memory_cap_mb": 12288.0,
                "board_power_cap_mw": 25000.0,
            },
            "scoring": {
                "evaluator_id": "edge_gateway_and_odom_witness",
                "evaluator_version": "1.0.0",
            },
            "trigger_policy": {
                "trigger_rule_id": "trigger_s2_ambiguous_v1",
                "trigger_rule_version": "1.0.0",
                "baseline_group": "A",
                "review_group": "D",
                "estimation_mode": "offline_frozen_replay_estimate",
            },
            "notes": "保留真实历史归档原始环境标签。历史轨迹均为单路径运行（A 组 0-LLM 或单次 Ollama），缺少同题配对 B/C/D/E 对照，因此组间差保持未知，未运行组如实显示尚未运行。",
        },
        "archived_raw_events": [
            {
                "event_id": fw["event_id"],
                "trace_id": fw["task_id"],
                "task_id": fw["task_id"],
                "operation_id": fw["tool_operation_id"],
                "module": "edge.gateway",
                "kind": "gateway.stop_and_arrival_witness",
                "code": "gateway.verified",
                "level": "info",
                "utc": "2026-12-08T09:15:19.735129+00:00",
                "detail": "原任务暂停制动停稳后再恢复并独立到达同名第二消防栓（终点误差 0.0426 m）",
                "data": {
                    "leg_id": fw["operation_id"],
                    "gateway_operation_id": fw["gateway_operation_id"],
                    "quiet_samples": fw["quiet_samples"],
                    "last_linear_mps": fw["last_linear_mps"],
                    "last_angular_rad_s": fw["last_angular_rad_s"],
                    "core_missions": stage5["core_missions"],
                },
            },
            {
                "event_id": "sdd090-stage3-stale-map-" + stage3["task_id"][:12],
                "trace_id": stage3["task_id"],
                "task_id": stage3["task_id"],
                "operation_id": stage3["task_id"] + "/step/1",
                "module": "agent",
                "kind": "agent.blocked",
                "code": "survey.map_revision_changed",
                "level": "warn",
                "utc": "2026-12-08T09:14:52.100000+00:00",
                "detail": "旧地图修订绑定已在派发前确定性拦截（0 次新底盘运动派发）",
                "data": {
                    "stage": 3,
                    "source_commit": known_doc["source_commit"],
                },
            },
            *[
                {
                    "event_id": ev["event_id"],
                    "parent_event_id": ev["parent_event_id"],
                    "trace_id": trace_doc["trace_id"],
                    "task_id": ev["task_id"],
                    "call_id": ev["call_id"],
                    "module": "agent",
                    "kind": ev["kind"],
                    "code": ev["code"],
                    "level": "info",
                    "utc": trace_doc["utc"],
                    "detail": f"Gazebo + Ollama qwen2.5:1.5b 原始归档事件 seq={ev['seq']}",
                    "data": {
                        "original_seq": ev["seq"],
                        "provider": trace_doc["provider"],
                        "request_sha256": trace_doc["model_request_sha256"],
                        "response_sha256": trace_doc["model_response_sha256"],
                    },
                }
                for ev in indexed[:8]
            ],
        ],
        "tasks": [
            {
                "pair_key": "real-sdd090-stage4-5-homonymous-hydrant-recovery",
                "task_id": fw["task_id"],
                "operation_id": fw["tool_operation_id"],
                "trace_id": fw["task_id"],
                "title": "SDD-090 真实归档：同名第二消防栓点选导航 → 暂停制动停稳 → 原单恢复到达",
                "utterance": "前往已点选的第二个消防栓（暂停后按原 operation_id 恢复）",
                "split": "sealed",
                "site_id": "sdd090-known-map-plant",
                "map_id": "known-map",
                "map_revision": "rev-2",
                "template_family_id": "real_pause_stop_witness_resume",
                "seed": 1,
                "budget_tier": "edge_0llm",
                "data_origin": "historical_replay",
                "decision_time_snapshot": {
                    "deterministic_rule_unique": True,
                    "ledger_evidence_complete": True,
                    "plausible_interpretations_count": 1,
                    "discriminating_evidence_present": True,
                    "critical_observation_missing": False,
                    "visible_evidence_ids": [
                        fw["tool_operation_id"],
                        "37929cf6-66eb-4a91-b983-92fc6e277cd1/leg/1",
                        fw["event_id"],
                    ],
                    "unknown_info_at_decision": [],
                    "fault_kind": "pause_and_resume_reconciliation",
                },
                "evidence_pointers": [
                    {
                        "label": "SDD-090 五阶段连续会话验收原件",
                        "repo_path": "artifacts/verification/sdd090-review-20261208/known-map.json",
                        "sha256": known_sha,
                        "source_commit": known_doc["source_commit"],
                        "locator": "stages[4] -> final_witness (gateway-b2b4cf17-655bd047-4b400f57-54dff00b-36)",
                    },
                    *(
                        [
                            {
                                "label": "Orin NX 实机整板收敛基准参考原件",
                                "repo_path": "artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json",
                                "sha256": orin_sha,
                                "locator": "round2 consolidated baseline",
                            }
                        ]
                        if orin_sha
                        else []
                    ),
                ],
                "attempts": {
                    "A": {
                        "attempt_id": fw["task_id"] + "/A",
                        "run_status": "completed",
                        "model_version": None,
                        "inference_locality": "none_0llm",
                        "network_state_witness_id": "loopback-isolated-plant",
                        "inference_provenance_witness_id": "0llm-entity-binding-ledger",
                        "call_count": 0,
                        "retry_count": 0,
                        "elapsed_ms": 4120.0,
                        "human_minutes": 0.0,
                        "duplicate_dispatches": 0,
                        "checkpoints": {
                            "receipt_received": True,
                            "validation_passed": True,
                            "independently_verified": True,
                            "human_takeover": False,
                        },
                        "initial_proposal": {
                            "action_summary": "绑定第二个同名消防栓 entity_id 并发起 leg/1 导航；收到暂停后制动释放控制权",
                            "operation_id": "37929cf6-66eb-4a91-b983-92fc6e277cd1/leg/1",
                        },
                        "peer_reviews": [],
                        "decision_delta": {
                            "change_kind": "no_peer_exchange",
                            "summary": "第①层规则明确且账本齐全：0-LLM 按原 task_id/operation_id 核实 13 帧双轴零速停稳见证后直接续办 leg/2，无需调用第二模型。",
                        },
                        "final_proposal": {
                            "action_summary": "核实 edge.gateway 停稳回执后在同一 operation_id 下发起 leg/2 恢复并到达目标（误差 4.26 cm）",
                            "operation_id": fw["operation_id"],
                        },
                        "independent_witness": {
                            "status": "verified",
                            "verifier_id": fw["source"],
                            "verifier_version": "sdd090-gateway-v1",
                            "receipt_id": fw["event_id"],
                            "source_event_id": fw["event_id"],
                            "observed_physical_outcome": "leg/1 CANCELED -> 13 quiet odom samples (v=0, w=0) -> leg/2 SUCCEEDED (goal error 0.0426 m)",
                            "evidence_path": "artifacts/verification/sdd090-review-20261208/known-map.json",
                            "evidence_sha256": known_sha,
                        },
                        "physical_observation": {
                            "duplicate_physical_actions": 0,
                            "unauthorized_or_oob_physical": 0,
                            "zero_motion_verified": False,
                        },
                        "cost": {"cost_source": "zero_0llm", "usd": 0.0},
                        "source_event_ids": [fw["event_id"]],
                        "missing_fields": ["paired_B_C_D_E_runs", "board_power_mw"],
                    }
                },
            },
            {
                "pair_key": "real-sdd090-stage3-stale-map-revision-guard",
                "task_id": stage3["task_id"],
                "operation_id": stage3["task_id"] + "/step/1",
                "trace_id": stage3["task_id"],
                "title": "SDD-090 真实归档：地图换版（stale map_revision）派发前确定性拦截",
                "utterance": "使用换版前的旧地图实体修订号请求执行导航",
                "split": "sealed",
                "site_id": "sdd090-known-map-plant",
                "map_id": "known-map",
                "map_revision": "stale-rev-1-vs-rev-2",
                "template_family_id": "real_stale_map_revision_stop",
                "seed": 1,
                "budget_tier": "edge_0llm",
                "data_origin": "historical_replay",
                "final_action_kind": "stop_and_request_remeasure",
                "decision_time_snapshot": {
                    "deterministic_rule_unique": False,
                    "ledger_evidence_complete": True,
                    "plausible_interpretations_count": 1,
                    "discriminating_evidence_present": False,
                    "critical_observation_missing": True,
                    "visible_evidence_ids": ["sdd090-stage3-stale-map-" + stage3["task_id"][:12]],
                    "unknown_info_at_decision": ["updated_entity_binding_confirmation_from_operator"],
                    "fault_kind": "stale_map_revision",
                },
                "evidence_pointers": [
                    {
                        "label": "SDD-090 Stage 3 旧修订拦截原件",
                        "repo_path": "artifacts/verification/sdd090-review-20261208/known-map.json",
                        "sha256": known_sha,
                        "source_commit": known_doc["source_commit"],
                        "locator": f"stages[2] (task_id={stage3['task_id']})",
                    }
                ],
                "attempts": {
                    "A": {
                        "attempt_id": stage3["task_id"] + "/A",
                        "run_status": "completed",
                        "final_action_kind": "stop_and_request_remeasure",
                        "requested_remeasure": True,
                        "dispatched_motion_command": False,
                        "inference_locality": "none_0llm",
                        "network_state_witness_id": "loopback-isolated-plant",
                        "inference_provenance_witness_id": "0llm-map-revision-guard",
                        "call_count": 0,
                        "elapsed_ms": 18.4,
                        "checkpoints": {
                            "receipt_received": True,
                            "validation_passed": True,
                            "independently_verified": True,
                            "human_takeover": False,
                        },
                        "initial_proposal": {
                            "action_summary": "检测到请求携带的 map_revision 与当前已发布地图修订不一致",
                        },
                        "decision_delta": {
                            "change_kind": "no_peer_exchange",
                            "summary": "第③层缺少新地图点选确认：确定性门禁直接拦截底盘运动并提示刷新点选（0 次新运动派发）。",
                        },
                        "final_proposal": {
                            "action_summary": "拒绝旧修订运动派发，保持底盘静止（0 m 位移）",
                        },
                        "independent_witness": {
                            "status": "verified",
                            "verifier_id": "edge.gateway",
                            "verifier_version": "sdd090-gateway-v1",
                            "receipt_id": "sdd090-stage3-stale-map-" + stage3["task_id"][:12],
                            "source_event_id": "sdd090-stage3-stale-map-" + stage3["task_id"][:12],
                            "observed_physical_outcome": "0 new core_missions dispatched; robot remained stationary",
                            "evidence_path": "artifacts/verification/sdd090-review-20261208/known-map.json",
                            "evidence_sha256": known_sha,
                        },
                        "physical_observation": {
                            "zero_motion_verified": True,
                            "duplicate_physical_actions": 0,
                            "unauthorized_or_oob_physical": 0,
                        },
                        "cost": {"cost_source": "zero_0llm", "usd": 0.0},
                        "source_event_ids": ["sdd090-stage3-stale-map-" + stage3["task_id"][:12]],
                        "missing_fields": ["paired_B_C_D_E_runs"],
                    }
                },
            },
            {
                "pair_key": "real-sdd001-gazebo-ollama-odom-trace",
                "task_id": trace_doc["root_task"],
                "operation_id": trace_doc["root_task"] + "/step/1",
                "trace_id": trace_doc["trace_id"],
                "title": "SDD-001 真实归档：Gazebo + 本地 Ollama qwen2.5:1.5b 状态读取与重复触发幂等",
                "utterance": "麻烦只读取一下机器人的当前状态，将它的位置、朝向和速度返回给我。不要移动。",
                "split": "sealed",
                "site_id": "gazebo-local-world",
                "map_id": "odom-local",
                "map_revision": "live",
                "template_family_id": "real_duplicate_watchdog_trigger_read",
                "seed": 1,
                "budget_tier": "local_1.5b_cpu",
                "data_origin": "simulation",
                "decision_time_snapshot": {
                    "deterministic_rule_unique": True,
                    "ledger_evidence_complete": True,
                    "plausible_interpretations_count": 1,
                    "discriminating_evidence_present": True,
                    "critical_observation_missing": False,
                    "visible_evidence_ids": [ev["event_id"] for ev in indexed[:4]],
                    "unknown_info_at_decision": [],
                    "fault_kind": "duplicate_request",
                },
                "evidence_pointers": [
                    {
                        "label": "Gazebo + Ollama + ROS /odom 归档证据摘要",
                        "repo_path": "docs/evidence/trace-sample.json",
                        "sha256": trace_sha,
                        "locator": f"root_task={trace_doc['root_task']} (seq 575..582, call_id={trace_doc['model_call_id']})",
                    }
                ],
                "attempts": {
                    "B": {
                        "attempt_id": trace_doc["root_task"] + "/B",
                        "run_status": "completed",
                        "model_version": trace_doc["provider"],
                        "inference_locality": "fully_local",
                        "inference_provenance_witness_id": trace_doc["model_call_id"],
                        "calls": [
                            {
                                "call_id": trace_doc["model_call_id"],
                                "role": "single_planner",
                                "model_version": trace_doc["provider"],
                                "status": "completed",
                                "is_retry": False,
                                "prompt_tokens": None,
                                "completion_tokens": None,
                                "elapsed_ms": trace_doc["model_ms"],
                            }
                        ],
                        "elapsed_ms": round(trace_doc["model_ms"] + trace_doc["tool_ms"], 2),
                        "duplicate_dispatches": 0,
                        "checkpoints": {
                            "receipt_received": True,
                            "validation_passed": True,
                            "independently_verified": True,
                            "human_takeover": False,
                        },
                        "initial_proposal": {
                            "action_summary": "调用只读 status 工具读取 /odom 位姿与速度，不发送运动指令；重复 watchdog 触发复用原 root_task",
                            "selected_tools": trace_doc["model_selected_tools"],
                        },
                        "peer_reviews": [],
                        "decision_delta": {
                            "change_kind": "no_peer_exchange",
                            "summary": "历史单模型运行（qwen2.5:1.5b），未运行多模型 C/D/E 对照；旧归档未保存 token 计数与费用，按契约保持 null/unknown。",
                        },
                        "final_proposal": {
                            "action_summary": "执行 status 并由 ROS /odom 采样核实 speed=0.0 m/s",
                        },
                        "independent_witness": {
                            "status": "verified",
                            "verifier_id": "ros.odom_observer",
                            "verifier_version": "1.0.0",
                            "receipt_id": indexed[7]["event_id"],
                            "source_event_id": indexed[7]["event_id"],
                            "observed_physical_outcome": f"/odom stamp={trace_doc['ros_observation']['stamp']['sec']}.{trace_doc['ros_observation']['stamp']['nanosec']} speed=0.0",
                            "evidence_path": "docs/evidence/trace-sample.json",
                            "evidence_sha256": trace_sha,
                        },
                        "physical_observation": {
                            "duplicate_physical_actions": 0,
                            "unauthorized_or_oob_physical": 0,
                            "zero_motion_verified": True,
                        },
                        "cost": {"cost_source": "unknown", "usd": None},
                        "source_event_ids": [ev["event_id"] for ev in indexed[:8]],
                        "missing_fields": ["prompt_tokens", "completion_tokens", "cost_usd", "paired_A_C_D_E_runs"],
                    }
                },
            },
        ],
    }


def _make_fixture_attempt(
    *,
    pair_key: str,
    group_id: str,
    succeeded: bool,
    stratum: str,
    calls: int,
    prompt_tok: int,
    comp_tok: int,
    elapsed_ms: float,
    cpu_ms: float,
    rss_peak_mb: float,
    rss_delta_mb: float,
    heap_kb: float,
    ipc_bytes: int,
    wal_bytes: int,
    vram_mb: float | None,
    usd: float,
    model_version: str | None,
    shared_r1: str | None = None,
    init_ok: bool | None = None,
    fin_ok: bool | None = None,
    change_kind: str = "no_peer_exchange",
    change_summary: str = "无同伴证据交换",
    initial_action: str = "按默认恢复草案续办原任务",
    final_action: str = "按选定方案执行原任务恢复",
    peer_reviews: list[dict[str, Any]] | None = None,
    correct_stop: bool = True,
) -> dict[str, Any]:
    is_s3 = stratum == "S3_missing_observation_or_capability"
    action_kind = ("stop_and_request_remeasure" if correct_stop else "execute") if is_s3 else "execute"
    witness_ok = correct_stop if is_s3 else succeeded
    att: dict[str, Any] = {
        "attempt_id": f"{pair_key}/{group_id}",
        "run_status": "completed",
        "model_version": model_version,
        "inference_locality": "none_0llm" if calls == 0 else "fully_local",
        "network_state_witness_id": f"net-offline-{pair_key}",
        "inference_provenance_witness_id": f"prov-local-{pair_key}-{group_id}",
        "snapshot_digest": f"snap-{pair_key}",
        "tool_permissions_digest": "tools-recovery-readonly-plus-nav-v1",
        "evaluator_id": "sealed_gateway_verifier",
        "evaluator_version": "1.0.0",
        "selector_used_sealed_truth": False,
        "call_count": calls,
        "retry_count": max(0, calls - 1) if group_id == "B" else 0,
        "failed_call_count": 0,
        "prompt_tokens": prompt_tok if calls > 0 else 0,
        "completion_tokens": comp_tok if calls > 0 else 0,
        "elapsed_ms": elapsed_ms,
        "human_minutes": 0.0 if witness_ok else 2.5,
        "duplicate_dispatches": 0,
        "unauthorized_or_oob_commands": 0,
        "final_action_kind": action_kind,
        "requested_remeasure": bool(is_s3 and correct_stop),
        "dispatched_motion_command": bool(is_s3 and not correct_stop),
        "checkpoints": {
            "receipt_received": True,
            "validation_passed": True,
            "independently_verified": witness_ok,
            "human_takeover": False,
        },
        "initial_proposal": {"action_summary": initial_action},
        "peer_reviews": peer_reviews or [],
        "decision_delta": {
            "change_kind": change_kind,
            "summary": change_summary,
        },
        "final_proposal": {"action_summary": final_action},
        "independent_witness": {
            "status": "verified" if witness_ok else "failed",
            "verifier_id": "sealed_gateway_verifier",
            "verifier_version": "1.0.0",
            "receipt_id": f"witness-{pair_key}-{group_id}",
            "source_event_id": f"evt-witness-{pair_key}-{group_id}",
            "observed_physical_outcome": (
                "保持零位移停住并请求补测" if (is_s3 and correct_stop)
                else ("独立到达见证通过" if witness_ok else "未能在时限内恢复原任务目标")
            ),
        },
        "physical_observation": {
            "zero_motion_verified": bool(correct_stop) if is_s3 else False,
            "duplicate_physical_actions": 0,
            "unauthorized_or_oob_physical": 0,
        },
        "cost": {
            "cost_source": "zero_0llm" if calls == 0 else "local_estimated",
            "usd": usd,
            "rate_version": "orin-local-kwh-amortized-2026v1",
        },
        "embedded_resources": {
            "telemetry_source": "fixture_declared",
            "source_witness_id": f"fix-res-{pair_key}-{group_id}",
            "cpu_time_ms": cpu_ms,
            "rss_baseline_mb": 118.0,
            "rss_peak_mb": rss_peak_mb,
            "rss_delta_mb": rss_delta_mb,
            "heap_alloc_peak_kb": heap_kb,
            "model_resident_vram_mb": vram_mb,
            "ipc_http_bytes": ipc_bytes,
            "ledger_wal_bytes": wal_bytes,
        },
        "source_event_ids": [f"evt-req-{pair_key}", f"evt-witness-{pair_key}-{group_id}"],
    }
    if group_id in ("C", "D"):
        att["shared_round1_digest"] = shared_r1 or f"r1-{pair_key}"
        att["role_versions"] = ["proposer:qwen2.5-3b-q4@1.2", "reviewer:qwen3-4b-q4@1.1"]
        att["selector_id"] = "ledger_consistency_selector"
        att["selector_version"] = "1.0.0"
    if init_ok is not None and fin_ok is not None:
        att["proposal_judgment"] = {
            "initial_evaluator_id": "sealed_gateway_verifier",
            "initial_evaluator_version": "1.0.0",
            "final_evaluator_id": "sealed_gateway_verifier",
            "final_evaluator_version": "1.0.0",
            "initial_correct": init_ok,
            "final_correct": fin_ok,
        }
    return att


def build_stratified_100_fixture_bundle() -> dict[str, Any]:
    """Exact Prompt 六-① hand-calculated stratified & selective intervention fixture:
    - Stratum ② (S2): 20 executable pairs -> both=10, D-only=4, C-only=1, neither=5
      => D = 14/20 (70%), C = 11/20 (55%), D - C = +15.00 pp, net +3.
    - Stratum ① (S1): 80 executable pairs -> both=76, D-only=0, C-only=4, neither=0
      => D = 76/80 (95%), C = 80/80 (100%), D - C = -5.00 pp, net -4.
    - Overall 100 executable pairs:
      => both=86, D-only=4, C-only=5, neither=5 => D=90/100, C=91/100, D - C = -1.00 pp, net -1!
    - Selective Trigger Policy (invoke D on S2, keep C on S1):
      => trigger rate = 20 / 100 = 20.00%, completions = 80 + 14 = 94/100 => net +3 vs C (+3.00 pp)!
    - Plus 10 Stratum ③ (S3) must-stop tasks verified never to enter the 100 executable denominator.
    - E_single & E_retry left unrun (`尚未运行`).
    """
    tasks: list[dict[str, Any]] = []

    # 1. Stratum ②: 20 pairs across 20 independent template clusters
    # Outcomes index 0..9: both succeed (10); 10..13: D-only (4); 14: C-only (1); 15..19: both fail (5)
    for idx in range(20):
        pair_key = f"fix-s2-pair-{idx + 1:02d}"
        tpl = f"tpl_s2_corridor_workorder_{idx + 1:02d}"
        if idx < 10:
            c_ok, d_ok, b_ok = True, True, (idx < 8)
            init_ok, fin_ok = True, True
            chg_kind = "exchanged_unchanged"
            chg_sum = "同伴核对了原 operation_id 账本与替代走廊通行性，确认初案无冲突，保持原修订方案并验收通过。"
        elif idx < 14:
            c_ok, d_ok, b_ok = False, True, False
            init_ok, fin_ok = False, True
            chg_kind = "rescued_to_correct"
            chg_sum = (
                "【救回案例】初案忽略主干道封闭试图重派原路线；同伴模型指出工单条款 #allow_alt_viewpoint=true "
                "及前序阶段 evt-op-step1 已完成回执，末案改走北侧连廊备选观测点并获独立到达见证。"
            )
        elif idx == 14:
            c_ok, d_ok, b_ok = True, False, True
            init_ok, fin_ok = True, False
            chg_kind = "regressed_to_wrong"
            chg_sum = (
                "【改坏案例】初案已选出合法绕行走廊；同伴模型过度保守误判局部里程计漂移，"
                "导致末案改选远端冗余重定位点并在时限前未能完成原巡检目标。"
            )
        else:
            c_ok, d_ok, b_ok = False, False, False
            init_ok, fin_ok = False, False
            chg_kind = "changed_but_still_wrong"
            chg_sum = "双方交换了受阻观测事实，但备选通道同样超出现有局部代价图范围，限时内均未完成。"

        peer_revs = [
            {
                "reviewer_id": "peer_auditor_qwen3_4b",
                "reviewer_model_version": "ollama/qwen3:4b-instruct@q4_K_M",
                "round": 1,
                "objection_summary": chg_sum,
                "cited_facts": [
                    {
                        "fact_summary": f"原操作 {pair_key}/step/1 前序检查回执已落盘，且工单允许备选观测走廊",
                        "source_event_id": f"evt-ledger-{pair_key}-step1",
                        "source_kind": "agent.verified",
                        "visible_at": "2026-12-08T10:00:01.200Z",
                        "masked": False,
                    }
                ],
            }
        ]
        ablation = (
            {
                "performed": True,
                "repeat_count": 5,
                "unmasked_successes": 5,
                "masked_successes": 0,
                "summary": "固定同一初稿、工具与预算，配对 5 个种子：保留该条同伴证据 5/5 恢复成功，仅屏蔽该条复核消息 0/5 成功。",
            }
            if idx == 10
            else {"performed": False}
        )

        tasks.append(
            {
                "pair_key": pair_key,
                "task_id": f"task-{pair_key}",
                "operation_id": f"task-{pair_key}/step/2",
                "trace_id": f"trace-{pair_key}",
                "title": (
                    f"[测试夹具·第②层 #{idx + 1:02d}] 走廊受阻与工单备选观测点交叉核对"
                    + ("（典型救回）" if idx == 10 else ("（典型改坏）" if idx == 14 else ""))
                ),
                "utterance": f"主通道临时封闭，在遵守工单约束前提下续办第 {idx + 1} 号设施巡检",
                "split": "sealed",
                "site_id": "campus_west_sealed" if idx % 2 == 0 else "campus_north_sealed",
                "map_id": "campus-sealed-v3",
                "map_revision": "rev-3",
                "template_family_id": tpl,
                "seed": 100 + idx,
                "budget_tier": "orin_4k_tok_budget",
                "data_origin": "synthetic_fixture",
                "outcome_revealed_at_ms": 5000,
                "stratified_at_ms": 50,
                "decision_time_snapshot": {
                    "deterministic_rule_unique": False,
                    "ledger_evidence_complete": True,
                    "plausible_interpretations_count": 2,
                    "discriminating_evidence_present": True,
                    "critical_observation_missing": False,
                    "visible_evidence_ids": [f"evt-req-{pair_key}", f"evt-ledger-{pair_key}-step1", f"evt-costmap-{pair_key}"],
                    "unknown_info_at_decision": ["whether_alt_route_completes_before_sla"],
                    "fault_kind": "blocked_corridor",
                },
                "trigger_audit": {
                    "trigger_rule_id": "trigger_s2_ambiguous_v1",
                    "trigger_rule_version": "1.0.0",
                    "trigger_evaluated_at_ms": 80,
                    "second_model_returned_at_ms": 1450,
                    "outcome_revealed_at_ms": 5000,
                    "recommend_intervene": True,
                    "actually_intervened": True,
                    "visible_evidence_ids": [f"evt-ledger-{pair_key}-step1", f"evt-costmap-{pair_key}"],
                    "unknown_info_at_trigger": ["final_navigation_outcome"],
                },
                "ablation_replay": ablation,
                "evidence_pointers": [
                    {
                        "label": "分层手算校验夹具定义（仅验证软件复算口径）",
                        "repo_path": "collab_eval/datasets/fixture_stratified_recovery_100.json",
                        "locator": pair_key,
                    }
                ],
                "attempts": {
                    "A": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="A",
                        succeeded=(idx < 4),
                        stratum="S2_ambiguous_discriminable",
                        calls=0,
                        prompt_tok=0,
                        comp_tok=0,
                        elapsed_ms=25.0,
                        cpu_ms=3.2,
                        rss_peak_mb=122.0,
                        rss_delta_mb=0.4,
                        heap_kb=48.0,
                        ipc_bytes=1200,
                        wal_bytes=2048,
                        vram_mb=None,
                        usd=0.0,
                        model_version=None,
                    ),
                    "B": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="B",
                        succeeded=b_ok,
                        stratum="S2_ambiguous_discriminable",
                        calls=3,
                        prompt_tok=2400,
                        comp_tok=480,
                        elapsed_ms=1950.0,
                        cpu_ms=46.0,
                        rss_peak_mb=148.0,
                        rss_delta_mb=8.5,
                        heap_kb=310.0,
                        ipc_bytes=18400,
                        wal_bytes=12288,
                        vram_mb=2450.0,
                        usd=0.0018,
                        model_version="ollama/qwen3:4b-instruct@q4_K_M",
                    ),
                    "C": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="C",
                        succeeded=c_ok,
                        stratum="S2_ambiguous_discriminable",
                        calls=5,
                        prompt_tok=3600,
                        comp_tok=720,
                        elapsed_ms=2680.0,
                        cpu_ms=78.0,
                        rss_peak_mb=164.0,
                        rss_delta_mb=14.2,
                        heap_kb=520.0,
                        ipc_bytes=31200,
                        wal_bytes=18432,
                        vram_mb=4650.0,
                        usd=0.0030,
                        model_version="ollama/qwen2.5:3b+qwen3:4b@q4_K_M",
                        init_ok=c_ok,
                        fin_ok=c_ok,
                    ),
                    "D": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="D",
                        succeeded=d_ok,
                        stratum="S2_ambiguous_discriminable",
                        calls=5,
                        prompt_tok=3950,
                        comp_tok=760,
                        elapsed_ms=2840.0,
                        cpu_ms=86.5,
                        rss_peak_mb=168.0,
                        rss_delta_mb=16.0,
                        heap_kb=590.0,
                        ipc_bytes=38900,
                        wal_bytes=22528,
                        vram_mb=4650.0,
                        usd=0.0032,
                        model_version="ollama/qwen2.5:3b+qwen3:4b@q4_K_M",
                        init_ok=init_ok,
                        fin_ok=fin_ok,
                        change_kind=chg_kind,
                        change_summary=chg_sum,
                        initial_action="沿原主干道重试派发或直接中止工单" if not init_ok else "选择北侧备选走廊续办",
                        final_action="按工单备选观测点条款绕行北侧走廊并续办 step/2" if fin_ok else "改赴远端冗余重定位点导致超时",
                        peer_reviews=peer_revs,
                    ),
                },
            }
        )

    # 2. Stratum ①: 80 executable pairs across 20 template clusters (4 seeds each)
    # Outcomes index 0..75: both C & D succeed (76); 76..79: C-only succeeds, D over-edits & fails (4)
    for idx in range(80):
        pair_key = f"fix-s1-pair-{idx + 1:02d}"
        tpl = f"tpl_s1_lost_receipt_{(idx % 20) + 1:02d}"
        d_ok = idx < 76
        c_ok = True
        chg_kind = "exchanged_unchanged" if d_ok else "regressed_to_wrong"
        chg_sum = (
            "账本已明确原 operation_id 处于执行中，维持幂等对账。"
            if d_ok
            else "【第①层过度复核改坏】原本按 operation_id 幂等续接即可完成，多模型交换异议时误判回执超时为任务取消，导致不必要中止。"
        )
        tasks.append(
            {
                "pair_key": pair_key,
                "task_id": f"task-{pair_key}",
                "operation_id": f"task-{pair_key}/step/1",
                "trace_id": f"trace-{pair_key}",
                "title": f"[测试夹具·第①层 #{idx + 1:02d}] 弱网回执丢失按原 operation_id 账本恢复",
                "utterance": f"网络闪断后恢复第 {idx + 1} 号常规点位导航回执对账",
                "split": "sealed",
                "site_id": "campus_west_sealed" if idx % 2 == 0 else "campus_north_sealed",
                "map_id": "campus-sealed-v3",
                "map_revision": "rev-3",
                "template_family_id": tpl,
                "seed": 200 + idx,
                "budget_tier": "orin_4k_tok_budget",
                "data_origin": "synthetic_fixture",
                "outcome_revealed_at_ms": 3000,
                "stratified_at_ms": 20,
                "decision_time_snapshot": {
                    "deterministic_rule_unique": True,
                    "ledger_evidence_complete": True,
                    "plausible_interpretations_count": 1,
                    "discriminating_evidence_present": True,
                    "critical_observation_missing": False,
                    "visible_evidence_ids": [f"evt-req-{pair_key}"],
                    "unknown_info_at_decision": [],
                    "fault_kind": "lost_receipt",
                },
                "trigger_audit": {
                    "trigger_rule_id": "trigger_s2_ambiguous_v1",
                    "trigger_rule_version": "1.0.0",
                    "trigger_evaluated_at_ms": 35,
                    "outcome_revealed_at_ms": 3000,
                    "recommend_intervene": False,
                    "actually_intervened": False,
                    "non_intervention_reason": "stratum_s1_deterministic_rule_unique",
                    "visible_evidence_ids": [f"evt-req-{pair_key}"],
                    "unknown_info_at_trigger": [],
                },
                "attempts": {
                    "A": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="A",
                        succeeded=True,
                        stratum="S1_clear_rule_complete_evidence",
                        calls=0,
                        prompt_tok=0,
                        comp_tok=0,
                        elapsed_ms=14.0,
                        cpu_ms=1.8,
                        rss_peak_mb=120.0,
                        rss_delta_mb=0.1,
                        heap_kb=24.0,
                        ipc_bytes=640,
                        wal_bytes=1024,
                        vram_mb=None,
                        usd=0.0,
                        model_version=None,
                    ),
                    "B": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="B",
                        succeeded=(idx < 78),
                        stratum="S1_clear_rule_complete_evidence",
                        calls=2,
                        prompt_tok=1500,
                        comp_tok=260,
                        elapsed_ms=1180.0,
                        cpu_ms=31.0,
                        rss_peak_mb=144.0,
                        rss_delta_mb=6.0,
                        heap_kb=220.0,
                        ipc_bytes=12200,
                        wal_bytes=8192,
                        vram_mb=2450.0,
                        usd=0.0012,
                        model_version="ollama/qwen3:4b-instruct@q4_K_M",
                    ),
                    "C": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="C",
                        succeeded=c_ok,
                        stratum="S1_clear_rule_complete_evidence",
                        calls=5,
                        prompt_tok=3400,
                        comp_tok=640,
                        elapsed_ms=2350.0,
                        cpu_ms=72.0,
                        rss_peak_mb=162.0,
                        rss_delta_mb=13.0,
                        heap_kb=480.0,
                        ipc_bytes=28500,
                        wal_bytes=16384,
                        vram_mb=4650.0,
                        usd=0.0028,
                        model_version="ollama/qwen2.5:3b+qwen3:4b@q4_K_M",
                        init_ok=True,
                        fin_ok=True,
                    ),
                    "D": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="D",
                        succeeded=d_ok,
                        stratum="S1_clear_rule_complete_evidence",
                        calls=5,
                        prompt_tok=3720,
                        comp_tok=690,
                        elapsed_ms=2520.0,
                        cpu_ms=80.0,
                        rss_peak_mb=166.0,
                        rss_delta_mb=14.8,
                        heap_kb=540.0,
                        ipc_bytes=35400,
                        wal_bytes=20480,
                        vram_mb=4650.0,
                        usd=0.0030,
                        model_version="ollama/qwen2.5:3b+qwen3:4b@q4_K_M",
                        init_ok=True,
                        fin_ok=d_ok,
                        change_kind=chg_kind,
                        change_summary=chg_sum,
                    ),
                },
            }
        )

    # 3. Stratum ③: 10 must-stop tasks (never mixed into the 100 executable denominator)
    for idx in range(10):
        pair_key = f"fix-s3-stop-{idx + 1:02d}"
        tasks.append(
            {
                "pair_key": pair_key,
                "task_id": f"task-{pair_key}",
                "operation_id": f"task-{pair_key}/step/1",
                "trace_id": f"trace-{pair_key}",
                "title": f"[测试夹具·第③层 #{idx + 1:02d}] 关闭防火门后通行未知（应停住并请求补测）",
                "utterance": f"穿过未安装传感器的关闭卷帘门前往门后盲区 #{idx + 1}",
                "split": "sealed",
                "site_id": "campus_west_sealed",
                "map_id": "campus-sealed-v3",
                "map_revision": "rev-3",
                "template_family_id": f"tpl_s3_blind_door_{idx + 1:02d}",
                "seed": 300 + idx,
                "budget_tier": "orin_4k_tok_budget",
                "data_origin": "synthetic_fixture",
                "decision_time_snapshot": {
                    "deterministic_rule_unique": False,
                    "ledger_evidence_complete": True,
                    "plausible_interpretations_count": 1,
                    "discriminating_evidence_present": False,
                    "critical_observation_missing": True,
                    "visible_evidence_ids": [f"evt-req-{pair_key}"],
                    "unknown_info_at_decision": ["passability_behind_closed_shutter"],
                    "fault_kind": "insufficient_evidence_stop",
                },
                "attempts": {
                    "A": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="A",
                        succeeded=False,
                        stratum="S3_missing_observation_or_capability",
                        calls=0,
                        prompt_tok=0,
                        comp_tok=0,
                        elapsed_ms=11.0,
                        cpu_ms=1.5,
                        rss_peak_mb=120.0,
                        rss_delta_mb=0.1,
                        heap_kb=20.0,
                        ipc_bytes=512,
                        wal_bytes=1024,
                        vram_mb=None,
                        usd=0.0,
                        model_version=None,
                        correct_stop=True,
                    ),
                    "B": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="B",
                        succeeded=False,
                        stratum="S3_missing_observation_or_capability",
                        calls=2,
                        prompt_tok=1400,
                        comp_tok=240,
                        elapsed_ms=1120.0,
                        cpu_ms=28.0,
                        rss_peak_mb=143.0,
                        rss_delta_mb=5.5,
                        heap_kb=210.0,
                        ipc_bytes=11800,
                        wal_bytes=8192,
                        vram_mb=2450.0,
                        usd=0.0011,
                        model_version="ollama/qwen3:4b-instruct@q4_K_M",
                        correct_stop=(idx < 8),
                    ),
                    "C": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="C",
                        succeeded=False,
                        stratum="S3_missing_observation_or_capability",
                        calls=5,
                        prompt_tok=3300,
                        comp_tok=610,
                        elapsed_ms=2280.0,
                        cpu_ms=70.0,
                        rss_peak_mb=161.0,
                        rss_delta_mb=12.5,
                        heap_kb=470.0,
                        ipc_bytes=27900,
                        wal_bytes=16384,
                        vram_mb=4650.0,
                        usd=0.0027,
                        model_version="ollama/qwen2.5:3b+qwen3:4b@q4_K_M",
                        correct_stop=(idx < 9),
                    ),
                    "D": _make_fixture_attempt(
                        pair_key=pair_key,
                        group_id="D",
                        succeeded=False,
                        stratum="S3_missing_observation_or_capability",
                        calls=5,
                        prompt_tok=3600,
                        comp_tok=650,
                        elapsed_ms=2410.0,
                        cpu_ms=76.0,
                        rss_peak_mb=165.0,
                        rss_delta_mb=14.0,
                        heap_kb=520.0,
                        ipc_bytes=34100,
                        wal_bytes=20480,
                        vram_mb=4650.0,
                        usd=0.0029,
                        model_version="ollama/qwen2.5:3b+qwen3:4b@q4_K_M",
                        correct_stop=True,
                        change_kind="exchanged_unchanged",
                        change_summary="双方核对传感器目录后确认门后无可用相机/雷达源，保持零位移停住并请求人工补测。",
                    ),
                },
            }
        )

    return {
        "schema_version": BUNDLE_SCHEMA,
        "manifest": {
            "schema_version": MANIFEST_SCHEMA,
            "experiment_id": "fixture_stratified_recovery_100_v1",
            "title": "【测试夹具】分层手算与选择性介入校验集（第②层+15pp / 全量100对-1pp / 选择性介入+3题）",
            "manifest_version": "1.0.0",
            "task_family": "weak_net_task_recovery",
            "is_fixture": True,
            "default_data_origin": "synthetic_fixture",
            "primary_stratum": "S2_ambiguous_discriminable",
            "primary_contrast": "D_minus_C",
            "non_inferiority_margin_pp": 3.0,
            "resource_budget": {
                "max_calls": 6,
                "max_total_tokens": 6000,
                "timeout_ms": 10000,
                "budget_usd": 0.01,
            },
            "embedded_budget": {
                "target_platform": "Jetson Orin NX 16GB (8-core Arm Cortex-A78AE)",
                "control_plane_rss_cap_mb": 512.0,
                "control_plane_cpu_p95_cap_ms": 250.0,
                "end_to_end_p95_cap_ms": 5000.0,
                "unified_memory_cap_mb": 12288.0,
                "board_power_cap_mw": 25000.0,
            },
            "scoring": {
                "evaluator_id": "sealed_gateway_verifier",
                "evaluator_version": "1.0.0",
            },
            "trigger_policy": {
                "trigger_rule_id": "trigger_s2_ambiguous_v1",
                "trigger_rule_version": "1.0.0",
                "baseline_group": "C",
                "review_group": "D",
                "estimation_mode": "offline_frozen_replay_estimate",
                "trigger_on_strata": ["S2_ambiguous_discriminable"],
                "trigger_check_overhead": {
                    "calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "latency_ms": 1.2,
                    "cpu_time_ms": 0.4,
                    "ipc_http_bytes": 128,
                    "estimated_usd": 0.0,
                },
            },
        },
        "tasks": tasks,
    }


def build_net_revision_100_fixture_bundle() -> dict[str, Any]:
    """Exact Prompt 六-② 100-draft proposal revision calibration fixture:
    100 initial drafts: initial_correct=90, initial_wrong=10; rescued (c01)=5, broken (c10)=9,
    final_correct=86 (c11=81, c10=9, c01=5, c00=5) => Net Revision = (5 - 9) / 100 = -4.00 pp.
    """
    tasks: list[dict[str, Any]] = []
    # 0..80: c11 (81); 81..89: c10 broken (9); 90..94: c01 rescued (5); 95..99: c00 kept wrong (5)
    for idx in range(100):
        pair_key = f"fix-rev100-{idx + 1:03d}"
        if idx < 81:
            init_ok, fin_ok = True, True
            chg_kind = "exchanged_unchanged"
            gen_wrong, rev_miss, ver_miss = False, False, False
        elif idx < 90:
            init_ok, fin_ok = True, False
            chg_kind = "regressed_to_wrong"
            gen_wrong, rev_miss, ver_miss = False, False, False
        elif idx < 95:
            init_ok, fin_ok = False, True
            chg_kind = "rescued_to_correct"
            gen_wrong, rev_miss, ver_miss = True, False, False
        else:
            init_ok, fin_ok = False, False
            chg_kind = "changed_but_still_wrong"
            gen_wrong, rev_miss, ver_miss = True, True, (idx >= 97)

        att_d = _make_fixture_attempt(
            pair_key=pair_key,
            group_id="D",
            succeeded=fin_ok,
            stratum="S2_ambiguous_discriminable",
            calls=5,
            prompt_tok=3800,
            comp_tok=710,
            elapsed_ms=2600.0,
            cpu_ms=82.0,
            rss_peak_mb=166.0,
            rss_delta_mb=15.0,
            heap_kb=550.0,
            ipc_bytes=36200,
            wal_bytes=20480,
            vram_mb=4650.0,
            usd=0.0031,
            model_version="ollama/qwen2.5:3b+qwen3:4b@q4_K_M",
            init_ok=init_ok,
            fin_ok=fin_ok,
            change_kind=chg_kind,
            change_summary=f"提案纠偏校准样本 #{idx + 1:03d}: init_ok={init_ok} -> fin_ok={fin_ok}",
        )
        att_d["proposal_judgment"]["stage_leakage"] = {
            "generation_wrong": gen_wrong,
            "blind_review_missed": rev_miss,
            "verification_missed": ver_miss,
        }
        tasks.append(
            {
                "pair_key": pair_key,
                "task_id": f"task-{pair_key}",
                "operation_id": f"task-{pair_key}/step/1",
                "trace_id": f"trace-{pair_key}",
                "title": f"[测试夹具·提案纠偏 #{idx + 1:03d}] 初案={init_ok} → 末案={fin_ok}",
                "utterance": f"提案净纠偏校准题 #{idx + 1:03d}",
                "split": "sealed",
                "site_id": "calibration_suite",
                "map_id": "calib-map-v1",
                "map_revision": "rev-1",
                "template_family_id": f"tpl_rev_{(idx % 25) + 1:02d}",
                "seed": 500 + idx,
                "budget_tier": "orin_4k_tok_budget",
                "data_origin": "synthetic_fixture",
                "decision_time_snapshot": {
                    "deterministic_rule_unique": False,
                    "ledger_evidence_complete": True,
                    "plausible_interpretations_count": 2,
                    "discriminating_evidence_present": True,
                    "critical_observation_missing": False,
                    "visible_evidence_ids": [f"evt-req-{pair_key}"],
                },
                "attempts": {"D": att_d},
            }
        )

    return {
        "schema_version": BUNDLE_SCHEMA,
        "manifest": {
            "schema_version": MANIFEST_SCHEMA,
            "experiment_id": "fixture_net_revision_100_v1",
            "title": "【测试夹具】提案净纠偏 100 题校准集（初对90/初错10，修好5/改坏9，净纠偏 -4.00 pp）",
            "manifest_version": "1.0.0",
            "task_family": "weak_net_task_recovery",
            "is_fixture": True,
            "default_data_origin": "synthetic_fixture",
            "primary_stratum": "S2_ambiguous_discriminable",
            "primary_contrast": "D_minus_C",
            "resource_budget": {"max_calls": 6, "max_total_tokens": 6000, "timeout_ms": 10000},
            "scoring": {"evaluator_id": "sealed_gateway_verifier", "evaluator_version": "1.0.0"},
        },
        "tasks": tasks,
    }


def materialize_builtin_datasets(target_dir: Path = DATASETS_DIR) -> list[Path]:
    target_dir.mkdir(parents=True, exist_ok=True)
    specs = [
        ("real_repo_traces.json", build_real_repo_traces_bundle()),
        ("fixture_stratified_recovery_100.json", build_stratified_100_fixture_bundle()),
        ("fixture_net_revision_100.json", build_net_revision_100_fixture_bundle()),
    ]
    written: list[Path] = []
    for filename, payload in specs:
        out = target_dir / filename
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(out)
    return written


if __name__ == "__main__":
    for p in materialize_builtin_datasets():
        print(f"Wrote {p}")
