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
import math
import os
from pathlib import Path
import re
import tempfile

from edge_contracts import skill_workflow as contract


class ConsolidationError(ValueError):
    """Raised when a consolidation candidate violates approval, provenance, or safety gates."""


DEFAULT_FORBIDDEN_ENTITY_LITERALS = frozenset({
    "GATE-E", "GATE-W", "CH-01", "CH-02", "CH-03",
    "FH-01", "FH-02", "FH-03", "NORTH-HUB", "PLAZA", "AVENUE",
})


def _sanitize_arg_value(key: str, val, forbidden_literals: set[str]):
    if isinstance(val, (str, dict, list)):
        upper = json.dumps(val, ensure_ascii=False).upper()
        if any(lit in upper for lit in forbidden_literals):
            return f"$arg.{key}"
    return copy.deepcopy(val)


def _verified_trace(trace):
    """Incomplete traces must never be shortened into a different, seemingly valid workflow."""
    if not isinstance(trace, dict) or trace.get("status") != "SUCCEEDED" or trace.get("witness_verified") is not True:
        return False
    calls, steps = trace.get("llm_calls"), trace.get("steps")
    if type(calls) is not int or calls <= 0 or not isinstance(steps, list) or not 2 <= len(steps) <= 32:
        return False
    for step in steps:
        if (not isinstance(step, dict) or not isinstance(step.get("tool"), str)
                or not contract.TOOL_ID_RE.fullmatch(step["tool"])
                or step.get("effect") not in contract.VALID_STAGE_EFFECTS
                or not isinstance(step.get("args", {}), dict)):
            return False
    try:
        json.dumps(trace, allow_nan=False, sort_keys=True)
        contract.assert_no_forbidden_safety_keys(steps)
    except (ValueError, TypeError):
        return False
    return True


def extract_recurring_patterns(
    traces: list[dict],
    *,
    min_support: int = 2,
    forbidden_literals: set[str] | frozenset[str] | None = None,
) -> list[dict]:
    """Mine recurring verified Tier-3 multi-step tool compositions from archived execution traces."""
    forbidden = {str(x).upper() for x in (forbidden_literals or DEFAULT_FORBIDDEN_ENTITY_LITERALS)}
    grouped: dict[tuple[tuple[str, str], ...], list[dict]] = defaultdict(list)

    if type(min_support) is not int or min_support < 2:
        raise ConsolidationError("a recurring pattern requires at least two independent traces")
    seen = set()
    for tr in traces or ():
        if not _verified_trace(tr):
            continue
        identities = [tr[k] for k in ("task_id", "trace_id") if k in tr]
        if not identities or any(not isinstance(i, str) or not i.strip() for i in identities):
            continue
        ids = {i.strip() for i in identities}
        if ids & seen:
            continue
        seen.update(ids)
        skeleton = tuple((st["tool"], st["effect"]) for st in tr["steps"])
        grouped[skeleton].append(tr)

    patterns = []
    for skeleton, group in grouped.items():
        if len(group) < min_support:
            continue
        trace_ids = [(g.get("task_id") or g["trace_id"]).strip() for g in group]
        trace_digests = [contract.canonical_digest(g) for g in group]
        mean_calls = round(sum(int(g.get("llm_calls", 0)) for g in group) / len(group), 3)
        rep_steps = group[0]["steps"]
        parameterized_steps = []
        for idx, (tool_id, effect) in enumerate(skeleton):
            raw_args = rep_steps[idx].get("args", {})
            clean_args = {
                str(k): _sanitize_arg_value(str(k), v, forbidden)
                for k, v in raw_args.items()
            }
            parameterized_steps.append({
                "stage_id": f"stage_{idx + 1}_{re.sub(r'[^a-z0-9]+', '_', tool_id.lower()).strip('_')[:28]}",
                "primitive": tool_id,
                "effect": effect,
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
    candidate = contract.validate_skill(raw, source_name=f"candidate:{skill_id}")
    _validated_candidate(candidate)
    return candidate


def _validated_candidate(candidate):
    """Validate a single detached JSON snapshot. Never trust a caller's cached digest."""
    try:
        payload = {k: v for k, v in candidate.items() if k not in ("digest", "source")}
        raw = json.loads(json.dumps(payload, allow_nan=False))
        contract.assert_no_forbidden_safety_keys(raw)
        skill = contract.validate_skill(raw, source_name="consolidation")
        if (candidate.get("digest") != skill["digest"]
                or contract.canonical_digest(raw) != skill["digest"]):
            raise ValueError("candidate digest does not match the manifest")
        provenance = skill["consolidation_provenance"]
        count = provenance["support_count"]
        ids, digests = provenance["source_trace_ids"], provenance["source_trace_digests"]
        if (len(skill["stages"]) < 2 or type(count) is not int or count < 2
                or _metric(provenance, "mean_source_llm_calls") < 1
                or not isinstance(ids, list) or not isinstance(digests, list)
                or len(ids) != count or len(digests) != count
                or any(not isinstance(i, str) or not i.strip() for i in ids)
                or any(not re.fullmatch("[0-9a-f]{64}", d) for d in digests)
                or len({i.strip() for i in ids}) != count or len(set(digests)) != count):
            raise ValueError("missing or duplicate witness identities")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, re.error) as exc:
        raise ConsolidationError(f"invalid candidate: {exc}") from exc
    return skill


def _metric(record, name, *, rate=False):
    value = record.get(name)
    if (type(value) not in (int, float) or not math.isfinite(value)
            or value < 0 or (rate and value > 1)):
        raise ConsolidationError(f"invalid metric {name}")
    return value


def _check_report(report):
    """Allow legacy aggregate reports. If counts or scenarios are supplied, reconcile them."""
    if not isinstance(report, dict):
        raise ConsolidationError("expected a report")
    cats = report.get("by_category")
    if not isinstance(cats, dict) or not cats:
        raise ConsolidationError("missing categories")
    _metric(report, "mean_llm_calls")
    if "mean_context_bytes" in report:
        _metric(report, "mean_context_bytes")
    for name, row in [(None, report), *cats.items()]:
        if not isinstance(row, dict) or (row is not report and (not isinstance(name, str) or not name.strip())):
            raise ConsolidationError("invalid category")
        rate = _metric(row, "overall_pass_rate" if row is report else "pass_rate", rate=True)
        if "total" in row or "passed" in row:
            passed, total = row.get("passed"), row.get("total")
            if (type(total) is not int or total <= 0 or type(passed) is not int
                    or not 0 <= passed <= total or round(passed / total, 4) != round(rate, 4)):
                raise ConsolidationError("invalid sample count or rate")
    if "total" in report or any("total" in row for row in cats.values()):
        for metric in ("total", "passed"):
            if (any(metric not in row for row in cats.values())
                    or report.get(metric) != sum(row[metric] for row in cats.values())):
                raise ConsolidationError("missing category samples")
    if "rows" in report:
        rows = report["rows"]
        if not isinstance(rows, list) or len(rows) != report.get("total"):
            raise ConsolidationError("missing scenario rows")
        counts = {c: [0, 0] for c in cats}
        scenarios = set()
        for row in rows:
            if not isinstance(row, dict) or row.get("category") not in cats or type(row.get("passed")) is not bool:
                raise ConsolidationError("invalid scenario")
            name, case = row["category"], row.get("id")
            if not isinstance(case, str) or not case.strip() or (name, case) in scenarios:
                raise ConsolidationError("missing or duplicate scenario id")
            scenarios.add((name, case))
            counts[name][0] += 1
            counts[name][1] += int(row["passed"])
        if any(counts[c] != [info["total"], info["passed"]] for c, info in cats.items()):
            raise ConsolidationError("scenario counts differ")
        return scenarios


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
      4. Strict execution cost reduction: mean_llm_calls(cand) < mean_llm_calls(base).
    """
    reasons = []
    try:
        validated = _validated_candidate(candidate_skill)
        base_ids, cand_ids = _check_report(baseline_report), _check_report(candidate_report)
        if base_ids is not None and base_ids != cand_ids:
            raise ConsolidationError("scenario sets differ")
        for key in ("id", "version", "digest"):
            if candidate_report.get("skill_" + key, validated[key]) != validated[key]:
                raise ConsolidationError(f"wrong candidate {key}")
        base_cats, cand_cats = baseline_report["by_category"], candidate_report["by_category"]
        if base_cats.keys() != cand_cats.keys():
            raise ConsolidationError("category sets differ")
        for cat, info in base_cats.items():
            if "total" in info and info["total"] != cand_cats[cat].get("total"):
                raise ConsolidationError(f"sample count mismatch: {cat}")
    except (ValueError, TypeError, OverflowError) as exc:
        return {"admitted": False, "reasons": [f"invalid_evidence:{exc}"], "candidate_digest": None}

    base_sr = float(baseline_report["overall_pass_rate"])
    cand_sr = float(candidate_report["overall_pass_rate"])
    if cand_sr < base_sr:
        reasons.append(f"overall_sr_regressed:{cand_sr:.4f}<{base_sr:.4f}")

    category_deltas = {}
    for cat, b_info in base_cats.items():
        b_rate = float(b_info["pass_rate"])
        c_rate = float(cand_cats[cat]["pass_rate"])
        delta = round(c_rate - b_rate, 4)
        category_deltas[cat] = delta
        if c_rate < b_rate:
            reasons.append(f"category_regression:{cat}:{c_rate:.4f}<{b_rate:.4f}")

    base_calls = float(baseline_report["mean_llm_calls"])
    cand_calls = float(candidate_report["mean_llm_calls"])
    base_bytes = float(baseline_report.get("mean_context_bytes", 0.0))
    cand_bytes = float(candidate_report.get("mean_context_bytes", 0.0))
    if cand_calls >= base_calls:
        reasons.append(f"cost_not_reduced:calls={cand_calls:.3f}>={base_calls:.3f}")

    call_reduction_pct = round(100.0 * (base_calls - cand_calls) / base_calls, 2) if base_calls > 0 else 0.0
    byte_reduction_pct = (round(100.0 * (base_bytes - cand_bytes) / base_bytes, 2)
                          if base_bytes > 0 and "mean_context_bytes" in candidate_report else None)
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


def _replace_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _paths(skill_id, target_dir, backup_dir):
    if not isinstance(skill_id, str) or not contract.SKILL_ID_RE.fullmatch(skill_id):
        raise ConsolidationError("invalid skill id")
    dest = Path(target_dir) / f"{skill_id.replace('_', '-')}.skill.json"
    backup = (Path(backup_dir) if backup_dir is not None else dest.parent / ".rollback") / dest.name
    if dest.resolve() == backup.resolve():
        raise ConsolidationError("backup and target must be separate")
    return dest, backup, backup.with_suffix(".rollback.json")


def _snapshot(path, skill_id):
    data = path.read_bytes()
    try:
        raw = json.loads(data)
        json.dumps(raw, allow_nan=False)
        contract.assert_no_forbidden_safety_keys(raw)
        skill = contract.validate_skill(raw, source_name=path.name)
    except (ValueError, TypeError, re.error) as exc:
        raise ConsolidationError(f"invalid manifest: {path.name}") from exc
    if skill["id"] != skill_id:
        raise ConsolidationError("manifest identity mismatch")
    return data, skill["digest"]


def publish_approved_skill(
    candidate_skill: dict,
    *,
    gate_receipt: dict,
    approval_digest: str,
    target_dir: Path | str,
    backup_dir: Path | str | None = None,
) -> dict:
    """Atomically publish an approved skill manifest after verifying dual-gate & digest match."""
    if not isinstance(gate_receipt, dict) or gate_receipt.get("admitted") is not True or gate_receipt.get("reasons"):
        raise ConsolidationError("cannot publish rejected candidate")
    approved = _validated_candidate(candidate_skill)
    expected_digest = approved.pop("digest")
    approved.pop("source")
    if (approval_digest != expected_digest or approval_digest != gate_receipt.get("candidate_digest")
            or approved["id"] != gate_receipt.get("candidate_id")
            or approved["version"] != gate_receipt.get("candidate_version")):
        raise ConsolidationError("approval_digest does not match candidate_digest and gate_receipt")

    skill_id = approved["id"]
    dest, backup, marker = _paths(skill_id, target_dir, backup_dir)
    payload = (json.dumps(approved, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    previous_digest = None
    if dest.is_file():
        previous, previous_digest = _snapshot(dest, skill_id)
        if previous_digest == expected_digest:
            return {"published": True, "path": str(dest), "skill_id": skill_id,
                    "digest": expected_digest, "previous_digest": previous_digest, "unchanged": True}
        _replace_bytes(backup, previous)
    # A lost backup is never evidence that the skill was newly installed.
    receipt = {"skill_id": skill_id, "digest": expected_digest, "previous_digest": previous_digest}
    _replace_bytes(marker, json.dumps(receipt).encode("utf-8"))
    _replace_bytes(dest, payload)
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
    dest, backup, marker = _paths(skill_id, target_dir, backup_dir)
    if not dest.is_file():
        return {"rolled_back": False, "action": "not_found", "skill_id": skill_id, "digest": None}
    _, current_digest = _snapshot(dest, skill_id)
    try:
        receipt = json.loads(marker.read_bytes())
    except (OSError, ValueError) as exc:
        raise ConsolidationError("missing or invalid rollback record") from exc
    if (not isinstance(receipt, dict) or receipt.get("skill_id") != skill_id
            or receipt.get("digest") != current_digest or "previous_digest" not in receipt):
        raise ConsolidationError("rollback record does not match active skill")
    if receipt["previous_digest"] is None:
        dest.unlink()
        return {"rolled_back": True, "action": "removed_net_new", "skill_id": skill_id, "digest": None}
    if not backup.is_file():
        raise ConsolidationError("backup missing")
    previous, previous_digest = _snapshot(backup, skill_id)
    if previous_digest != receipt["previous_digest"]:
        raise ConsolidationError("backup digest mismatch")
    _replace_bytes(dest, previous)
    return {"rolled_back": True, "action": "restored_backup", "skill_id": skill_id, "digest": previous_digest}
