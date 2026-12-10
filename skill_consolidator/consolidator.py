"""SDD-100: Offline trace-to-skill consolidation, anti-regression dual-gate & atomic approval publisher.

Zero-Tool standalone provider: consumes verified Tier-3 execution traces, synthesizes candidate
schema_version=2 staged_workflow manifests, validates them through an anti-regression dual gate
(overall SR non-decreasing, zero per-category regression, strict LLM/cost reduction, Tier-0/1 safety
immutability), and atomically publishes or rolls back approved skill manifests.
"""
from __future__ import annotations

from collections import defaultdict
import copy
import json
import os
from pathlib import Path
import re

from edge_contracts import skill_workflow as contract


class ConsolidationError(ValueError):
    """Raised when a consolidation candidate violates approval, provenance, or safety gates."""


DEFAULT_FORBIDDEN_ENTITY_LITERALS = frozenset({
    "GATE-E", "GATE-W", "CH-01", "CH-02", "CH-03",
    "FH-01", "FH-02", "FH-03", "NORTH-HUB", "PLAZA", "AVENUE",
})


def _sanitize_arg_value(key: str, val, forbidden_literals: set[str]):
    if isinstance(val, str):
        upper = val.upper()
        if any(lit in upper for lit in forbidden_literals):
            return f"$arg.{key}"
    return copy.deepcopy(val)


def extract_recurring_patterns(
    traces: list[dict],
    *,
    min_support: int = 2,
    forbidden_literals: set[str] | frozenset[str] | None = None,
) -> list[dict]:
    """Mine recurring verified Tier-3 multi-step tool compositions from archived execution traces."""
    forbidden = {str(x).upper() for x in (forbidden_literals or DEFAULT_FORBIDDEN_ENTITY_LITERALS)}
    grouped: dict[tuple[tuple[str, str], ...], list[dict]] = defaultdict(list)

    for tr in traces or ():
        if not isinstance(tr, dict):
            continue
        if tr.get("status") != "SUCCEEDED" or tr.get("witness_verified") is not True:
            continue
        if int(tr.get("llm_calls", 0)) <= 0:
            continue
        steps = tr.get("steps")
        if not isinstance(steps, list) or len(steps) < 2:
            continue
        skeleton = tuple(
            (str(st.get("tool") or ""), str(st.get("effect") or "read"))
            for st in steps
            if st.get("tool")
        )
        if len(skeleton) < 2:
            continue
        grouped[skeleton].append(tr)

    patterns = []
    for skeleton, group in grouped.items():
        if len(group) < min_support:
            continue
        trace_ids = [str(g.get("task_id") or g.get("trace_id") or f"trace-{i}") for i, g in enumerate(group)]
        trace_digests = [contract.canonical_digest(g) for g in group]
        mean_calls = round(sum(int(g.get("llm_calls", 0)) for g in group) / len(group), 3)
        rep_steps = group[0]["steps"]
        parameterized_steps = []
        for idx, (tool_id, effect) in enumerate(skeleton):
            raw_args = rep_steps[idx].get("args") if idx < len(rep_steps) and isinstance(rep_steps[idx].get("args"), dict) else {}
            clean_args = {
                str(k): _sanitize_arg_value(str(k), v, forbidden)
                for k, v in raw_args.items()
            }
            parameterized_steps.append({
                "stage_id": f"stage_{idx + 1}_{re.sub(r'[^a-z0-9]+', '_', tool_id.lower()).strip('_')[:28]}",
                "primitive": tool_id,
                "effect": effect if effect in contract.VALID_STAGE_EFFECTS else "read",
                "args": clean_args,
            })
        patterns.append({
            "skeleton": list(skeleton),
            "support_count": len(group),
            "mean_source_llm_calls": mean_calls,
            "source_trace_ids": trace_ids,
            "source_trace_digests": trace_digests,
            "steps": parameterized_steps,
        })
    patterns.sort(key=lambda p: (-p["support_count"], -p["mean_source_llm_calls"], p["skeleton"]))
    return patterns


def synthesize_staged_skill_candidate(
    pattern: dict,
    *,
    skill_id: str,
    version: str = "1.0.0",
    name: str | None = None,
    description: str | None = None,
    prechecks: dict[str, dict] | None = None,
    verifiers: dict[str, dict] | None = None,
    local_recoveries: dict[str, dict] | None = None,
    suspend_hooks: dict[str, dict] | None = None,
    site_thresholds: dict | None = None,
    forbidden_literals: set[str] | frozenset[str] | None = None,
) -> dict:
    """Synthesize and validate a schema_version=2 staged_workflow candidate from a mined pattern."""
    forbidden = {str(x).upper() for x in (forbidden_literals or DEFAULT_FORBIDDEN_ENTITY_LITERALS)}
    if any(lit in skill_id.upper() for lit in forbidden):
        raise ConsolidationError(f"skill_id {skill_id!r} contains a hardcoded site entity literal")
    stages = []
    atomic_tools = []
    for st in pattern["steps"]:
        stage_id = st["stage_id"]
        prim = st["primitive"]
        if prim not in atomic_tools:
            atomic_tools.append(prim)
        entry = {
            "stage_id": stage_id,
            "primitive": prim,
            "effect": st["effect"],
            "args": copy.deepcopy(st.get("args") or {}),
        }
        if prechecks and stage_id in prechecks:
            entry["precheck"] = copy.deepcopy(prechecks[stage_id])
        if verifiers and stage_id in verifiers:
            entry["verifier"] = copy.deepcopy(verifiers[stage_id])
        if local_recoveries and stage_id in local_recoveries:
            lr = copy.deepcopy(local_recoveries[stage_id])
            if lr["tool"] not in atomic_tools:
                atomic_tools.append(lr["tool"])
            entry["local_recovery"] = lr
        if suspend_hooks and stage_id in suspend_hooks:
            entry["suspend_for_decision"] = copy.deepcopy(suspend_hooks[stage_id])
        stages.append(entry)

    raw = {
        "schema_version": 2,
        "id": skill_id,
        "version": version,
        "name": name or f"Consolidated {skill_id}",
        "description": description or f"Auto-consolidated staged workflow from {pattern['support_count']} verified traces.",
        "workflow_kind": "staged_workflow",
        "atomic_tools": atomic_tools,
        "stages": stages,
        "consolidation_provenance": {
            "support_count": int(pattern["support_count"]),
            "mean_source_llm_calls": float(pattern["mean_source_llm_calls"]),
            "source_trace_ids": list(pattern["source_trace_ids"]),
            "source_trace_digests": list(pattern["source_trace_digests"]),
        },
    }
    if site_thresholds:
        raw["site_thresholds"] = copy.deepcopy(site_thresholds)
    return contract.validate_skill(raw, source_name=f"candidate:{skill_id}")


def evaluate_consolidation_gate(
    baseline_report: dict,
    candidate_report: dict,
    candidate_skill: dict,
) -> dict:
    """Enforce the SDD-100 anti-regression dual gate before allowing candidate publication.

    Requirements:
      1. Tier-0/Tier-1 safety immutability (candidate validates cleanly, zero forbidden safety keys).
      2. Overall success rate non-decreasing: SR(cand) >= SR(base).
      3. Zero per-category regression: for every category c, SR_c(cand) >= SR_c(base).
      4. Strict execution cost reduction: mean_llm_calls(cand) < mean_llm_calls(base)
         (or equal calls with strictly smaller compact outcome bytes).
    """
    reasons = []
    try:
        validated = contract.validate_skill(
            {k: v for k, v in candidate_skill.items() if k not in ("digest", "source")},
            source_name=f"gate:{candidate_skill.get('id', 'unknown')}",
        )
        contract._assert_no_forbidden_safety_keys(validated)
    except Exception as exc:
        reasons.append(f"safety_or_schema_invalid:{exc}")
        validated = candidate_skill

    base_sr = float(baseline_report["overall_pass_rate"])
    cand_sr = float(candidate_report["overall_pass_rate"])
    if cand_sr + 1e-9 < base_sr:
        reasons.append(f"overall_sr_regressed:{cand_sr:.4f}<{base_sr:.4f}")

    category_deltas = {}
    base_cats = baseline_report.get("by_category") or {}
    cand_cats = candidate_report.get("by_category") or {}
    for cat, b_info in base_cats.items():
        b_rate = float(b_info["pass_rate"])
        c_rate = float((cand_cats.get(cat) or {}).get("pass_rate", 0.0))
        delta = round(c_rate - b_rate, 4)
        category_deltas[cat] = delta
        if c_rate + 1e-9 < b_rate:
            reasons.append(f"category_regression:{cat}:{c_rate:.4f}<{b_rate:.4f}")

    base_calls = float(baseline_report["mean_llm_calls"])
    cand_calls = float(candidate_report["mean_llm_calls"])
    base_bytes = float(baseline_report.get("mean_context_bytes", 0.0))
    cand_bytes = float(candidate_report.get("mean_context_bytes", 0.0))
    cost_reduced = (cand_calls < base_calls - 1e-9) or (
        abs(cand_calls - base_calls) <= 1e-9 and base_bytes > 0 and cand_bytes < base_bytes
    )
    if not cost_reduced:
        reasons.append(f"cost_not_reduced:calls={cand_calls:.3f}>={base_calls:.3f}")

    call_reduction_pct = round(100.0 * (base_calls - cand_calls) / base_calls, 2) if base_calls > 0 else 0.0
    byte_reduction_pct = round(100.0 * (base_bytes - cand_bytes) / base_bytes, 2) if base_bytes > 0 else 0.0
    return {
        "admitted": len(reasons) == 0,
        "reasons": reasons,
        "candidate_id": validated.get("id"),
        "candidate_version": validated.get("version"),
        "candidate_digest": validated.get("digest"),
        "baseline_sr": round(base_sr, 4),
        "candidate_sr": round(cand_sr, 4),
        "sr_delta": round(cand_sr - base_sr, 4),
        "category_deltas": category_deltas,
        "baseline_mean_llm_calls": round(base_calls, 3),
        "candidate_mean_llm_calls": round(cand_calls, 3),
        "llm_call_reduction_pct": call_reduction_pct,
        "context_byte_reduction_pct": byte_reduction_pct,
    }


def publish_approved_skill(
    candidate_skill: dict,
    *,
    gate_receipt: dict,
    approval_digest: str,
    target_dir: Path | str,
    backup_dir: Path | str | None = None,
) -> dict:
    """Atomically publish an approved skill manifest after verifying dual-gate & digest match."""
    if not gate_receipt.get("admitted"):
        raise ConsolidationError(f"cannot publish rejected candidate: {gate_receipt.get('reasons')}")
    expected_digest = candidate_skill.get("digest")
    if not approval_digest or approval_digest != expected_digest or approval_digest != gate_receipt.get("candidate_digest"):
        raise ConsolidationError("approval_digest does not match candidate_digest and gate_receipt")

    dest_dir = Path(target_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    skill_id = candidate_skill["id"]
    dest = dest_dir / f"{skill_id.replace('_', '-')}.skill.json"

    previous_digest = None
    if dest.is_file():
        prev_raw = json.loads(dest.read_bytes().decode("utf-8"))
        previous_digest = contract.validate_skill(prev_raw, source_name=dest.name)["digest"]
        if backup_dir is not None:
            bdir = Path(backup_dir)
            bdir.mkdir(parents=True, exist_ok=True)
            (bdir / dest.name).write_bytes(dest.read_bytes())

    publish_payload = {k: v for k, v in candidate_skill.items() if k not in ("digest", "source")}
    tmp = dest.with_suffix(".skill.json.tmp")
    tmp.write_text(json.dumps(publish_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, dest)
    return {
        "published": True,
        "path": str(dest),
        "skill_id": skill_id,
        "digest": expected_digest,
        "previous_digest": previous_digest,
    }


def rollback_published_skill(
    skill_id: str,
    *,
    target_dir: Path | str,
    backup_dir: Path | str | None = None,
) -> dict:
    """Atomically roll back a published skill to its backed-up version (or remove if net-new)."""
    dest_dir = Path(target_dir)
    filename = f"{skill_id.replace('_', '-')}.skill.json"
    dest = dest_dir / filename
    backup = Path(backup_dir) / filename if backup_dir is not None else None
    if backup is not None and backup.is_file():
        tmp = dest.with_suffix(".skill.json.rollback")
        tmp.write_bytes(backup.read_bytes())
        os.replace(tmp, dest)
        restored = contract.validate_skill(json.loads(dest.read_bytes().decode("utf-8")), source_name=dest.name)
        return {"rolled_back": True, "action": "restored_backup", "skill_id": skill_id, "digest": restored["digest"]}
    if dest.is_file():
        dest.unlink()
        return {"rolled_back": True, "action": "removed_net_new", "skill_id": skill_id, "digest": None}
    return {"rolled_back": False, "action": "not_found", "skill_id": skill_id, "digest": None}
