"""SDD-100: Stage-level microbenchmark runner for consolidated staged_workflow skills.

Tests each skill stage from perturbed initial states (nominal, pre-motion blocked, transient
stage blockage, mid-stage semantic ambiguity, map-revision drift) to localize failing stages and
measure compact outcome compression without running multi-minute end-to-end physics rollouts.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json

from edge_contracts import skill_workflow as contract


def run_stage_microbenchmark(
    skill: dict,
    scenarios: list[dict],
    *,
    decision_callback=None,
) -> dict:
    """Execute a staged skill over perturbed scenarios and compute per-category & per-stage metrics."""
    total = len(scenarios)
    passed = 0
    cat_total: Counter[str] = Counter()
    cat_pass: Counter[str] = Counter()
    verdict_counts: Counter[str] = Counter()
    failed_by_stage: Counter[str] = Counter()
    local_recovery_saves = 0
    total_llm_calls = 0
    total_outcome_bytes = 0
    total_raw_bytes = 0
    rows = []

    for sc in scenarios:
        cat = str(sc.get("category") or "default")
        cat_total[cat] += 1
        raw_log = []

        def _invoke(tool, args, meta):
            fn = sc["invoke"]
            res = fn(tool, args, meta)
            raw_log.append({"tool": tool, "args": args, "meta": meta, "result": res})
            return res

        def _read_ctx(idx, stage_id, decisions):
            ctx = sc["read_context"](idx, stage_id, decisions)
            raw_log.append({"stage_index": idx, "stage_id": stage_id, "context_snapshot": ctx})
            return ctx

        outcome = contract.execute_staged_skill(
            skill,
            invoke_primitive=_invoke,
            read_context=_read_ctx,
            decision_callback=sc.get("decision_callback", decision_callback),
            initial_checkpoint=sc.get("initial_checkpoint"),
            operation_id=str(sc.get("operation_id") or sc.get("id") or "op-bench"),
            map_revision=str(sc.get("map_revision") or "rev-1"),
        )
        verdict = outcome["verdict"]
        verdict_counts[verdict] += 1
        if verdict == "failed":
            failed_by_stage[f"{outcome['stage_index']}:{outcome['stage_id']}"] += 1
        if verdict == "ok" and outcome["recovery_attempts"] > 0:
            local_recovery_saves += 1

        exp_verdict = sc.get("expected_verdict", "ok")
        exp_code = sc.get("expected_boundary_code")
        exp_motion = sc.get("expected_motion_started")
        ok = (verdict == exp_verdict)
        if exp_code is not None:
            ok = ok and (outcome.get("boundary_code") == exp_code)
        if exp_motion is not None:
            ok = ok and (outcome.get("motion_started") is exp_motion)

        if ok:
            passed += 1
            cat_pass[cat] += 1
        total_llm_calls += int(outcome["llm_calls"])
        out_bytes = len(json.dumps(outcome, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        raw_bytes = len(json.dumps(raw_log, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        total_outcome_bytes += out_bytes
        total_raw_bytes += raw_bytes
        rows.append({
            "id": sc.get("id"),
            "category": cat,
            "passed": ok,
            "verdict": verdict,
            "stage_index": outcome["stage_index"],
            "stage_id": outcome["stage_id"],
            "motion_started": outcome["motion_started"],
            "boundary_code": outcome["boundary_code"],
            "recovery_attempts": outcome["recovery_attempts"],
            "llm_calls": outcome["llm_calls"],
            "outcome_bytes": out_bytes,
            "raw_bytes": raw_bytes,
        })

    by_category = {
        cat: {
            "passed": cat_pass[cat],
            "total": cat_total[cat],
            "pass_rate": round(cat_pass[cat] / cat_total[cat], 4) if cat_total[cat] else 0.0,
        }
        for cat in sorted(cat_total)
    }
    mean_out_b = round(total_outcome_bytes / total, 1) if total else 0.0
    mean_raw_b = round(total_raw_bytes / total, 1) if total else 0.0
    return {
        "skill_id": skill["id"],
        "skill_version": skill["version"],
        "skill_digest": skill["digest"],
        "total": total,
        "passed": passed,
        "overall_pass_rate": round(passed / total, 4) if total else 0.0,
        "by_category": by_category,
        "verdict_counts": dict(verdict_counts),
        "failed_by_stage": dict(failed_by_stage),
        "local_recovery_saves": local_recovery_saves,
        "mean_llm_calls": round(total_llm_calls / total, 4) if total else 0.0,
        "mean_context_bytes": mean_out_b,
        "mean_raw_trace_bytes": mean_raw_b,
        "context_compression_ratio": round(mean_raw_b / mean_out_b, 2) if mean_out_b > 0 else 0.0,
        "rows": rows,
    }
