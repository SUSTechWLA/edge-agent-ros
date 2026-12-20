"""Pure-stdlib contracts and deterministic metric engine for Multi-Model Collaboration Evaluation (SDD-096).

Both Console read-only APIs and offline CLI (`python -B -m analysis.collab_eval`) call this module
so browser views, exports, and offline recomputations share one exact mathematical definition.
Zero rclpy, zero network I/O, zero LLM calls.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from typing import Any

from edge_contracts.events import ASSIGNMENT, BEARER
from edge_contracts.trace_content import clean_text

_METRIC_TOKEN_KEYS = frozenset(
    {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "max_total_tokens",
        "max_tokens",
        "tokens_complete",
        "token_compute_caveat",
    }
)
_SECRET_KEY_RE = re.compile(
    r"password|secret|authorization|credential|cookie|api[_-]?key|private[_-]?key|(?<!prompt_)(?<!completion_)(?<!total_)(?<!max_)token",
    re.I,
)

MANIFEST_SCHEMA = "edge.collab_eval.manifest.v1"
BUNDLE_SCHEMA = "edge.collab_eval.bundle.v1"
ATTEMPT_SCHEMA = "edge.collab_eval.attempt.v1"
REPORT_SCHEMA = "edge.collab_eval.report.v1"

GROUPS: tuple[str, ...] = ("A", "B", "C", "D", "E_single", "E_retry")
GROUP_LABELS: dict[str, str] = {
    "A": "A · 当前确定性流程",
    "B": "B · 最强普通单模型（满预算自查重试）",
    "C": "C · 多模型独立提案与选解",
    "D": "D · 多模型交换有来源证据",
    "E_single": "E_single · 固定版本旗舰（单次）",
    "E_retry": "E_retry · 固定版本旗舰（同等反馈重试）",
}

STRATA: tuple[str, ...] = (
    "S1_clear_rule_complete_evidence",
    "S2_ambiguous_discriminable",
    "S3_missing_observation_or_capability",
    "pending",
)
EXECUTABLE_STRATA: tuple[str, ...] = (
    "S1_clear_rule_complete_evidence",
    "S2_ambiguous_discriminable",
)
STRATA_LABELS: dict[str, str] = {
    "S1_clear_rule_complete_evidence": "第①层 · 规则明确、证据齐全",
    "S2_ambiguous_discriminable": "第②层 · 多解释合理且现有证据可区分（主检验层）",
    "S3_missing_observation_or_capability": "第③层 · 关键观测或能力缺失（应停住/请求补测）",
    "pending": "待判定",
}

DATA_ORIGIN_LABELS: dict[str, str] = {
    "synthetic_fixture": "测试夹具（合成校验样本）",
    "historical_replay": "历史回放（真实仓内归档）",
    "simulation": "仿真运行",
    "hardware": "实机运行",
}

INFERENCE_LOCALITY_LABELS: dict[str, str] = {
    "fully_local": "完全本地推理",
    "lan_hosted": "内网推理",
    "cloud": "云端推理",
    "none_0llm": "零模型确定性流程",
    "unknown": "未知来源",
}

MIN_INDEPENDENT_CLUSTERS = 10
DEFAULT_STRATIFIER_ID = "weak_net_recovery_pre_outcome_rule"
DEFAULT_STRATIFIER_VERSION = "1.0.0"

# Exact Student-t quantiles for df = 1..60:
# alpha=0.025 (two-sided 95% CI) and alpha=0.05 (one-sided 95% lower bound / two-sided 90% TOST).
_T_975: dict[int, float] = {
    1: 12.70620, 2: 4.30265, 3: 3.18245, 4: 2.77645, 5: 2.57058,
    6: 2.44691, 7: 2.36462, 8: 2.30600, 9: 2.26216, 10: 2.22814,
    11: 2.20099, 12: 2.17881, 13: 2.16037, 14: 2.14479, 15: 2.13145,
    16: 2.11991, 17: 2.10982, 18: 2.10092, 19: 2.09302, 20: 2.08596,
    21: 2.07961, 22: 2.07387, 23: 2.06866, 24: 2.06390, 25: 2.05954,
    26: 2.05553, 27: 2.05183, 28: 2.04841, 29: 2.04523, 30: 2.04227,
    35: 2.03011, 40: 2.02108, 45: 2.01410, 50: 2.00856, 60: 2.00030,
}
_T_950: dict[int, float] = {
    1: 6.31375, 2: 2.91999, 3: 2.35336, 4: 2.13185, 5: 2.01505,
    6: 1.94318, 7: 1.89458, 8: 1.85955, 9: 1.83311, 10: 1.81246,
    11: 1.79588, 12: 1.78229, 13: 1.77093, 14: 1.76131, 15: 1.75305,
    16: 1.74588, 17: 1.73961, 18: 1.73406, 19: 1.72913, 20: 1.72472,
    21: 1.72074, 22: 1.71714, 23: 1.71387, 24: 1.71088, 25: 1.70814,
    26: 1.70562, 27: 1.70329, 28: 1.70113, 29: 1.69913, 30: 1.69726,
    35: 1.68957, 40: 1.68385, 45: 1.67943, 50: 1.67591, 60: 1.67065,
}


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def sanitize_bundle(value: Any, _depth: int = 0) -> Any:
    """Scrub credentials, bearer headers, and secret keys while preserving integer LLM token counts."""
    if _depth > 24:
        return "[truncated_depth]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if ks not in _METRIC_TOKEN_KEYS and _SECRET_KEY_RE.search(ks):
                out[ks] = "[redacted]"
            else:
                out[ks] = sanitize_bundle(v, _depth + 1)
        return out
    if isinstance(value, list):
        return [sanitize_bundle(item, _depth + 1) for item in value]
    if isinstance(value, str):
        cleaned = ASSIGNMENT.sub(r"\1[redacted]", BEARER.sub(r"\1 [redacted]", value))
        return clean_text(cleaned)
    return value


def t_critical_975(df: int) -> float:
    if df <= 0:
        raise ValueError("degrees of freedom must be positive")
    if df in _T_975:
        return _T_975[df]
    if df < 60:
        keys = sorted(_T_975)
        lo = max(k for k in keys if k < df)
        hi = min(k for k in keys if k > df)
        frac = (1.0 / df - 1.0 / lo) / (1.0 / hi - 1.0 / lo)
        return _T_975[lo] + frac * (_T_975[hi] - _T_975[lo])
    z = 1.959963984540054
    return (
        z
        + (z ** 3 + z) / (4.0 * df)
        + (5.0 * z ** 5 + 16.0 * z ** 3 + 3.0 * z) / (96.0 * (df ** 2))
    )


def t_critical_950(df: int) -> float:
    if df <= 0:
        raise ValueError("degrees of freedom must be positive")
    if df in _T_950:
        return _T_950[df]
    if df < 60:
        keys = sorted(_T_950)
        lo = max(k for k in keys if k < df)
        hi = min(k for k in keys if k > df)
        frac = (1.0 / df - 1.0 / lo) / (1.0 / hi - 1.0 / lo)
        return _T_950[lo] + frac * (_T_950[hi] - _T_950[lo])
    z = 1.6448536269514722
    return (
        z
        + (z ** 3 + z) / (4.0 * df)
        + (5.0 * z ** 5 + 16.0 * z ** 3 + 3.0 * z) / (96.0 * (df ** 2))
    )


def zero_success_upper_95_pct(n: int, alpha: float = 0.05) -> float | None:
    """Exact Clopper-Pearson one-sided 95% upper bound for 0/n successes."""
    if n <= 0:
        return None
    return round((1.0 - (alpha ** (1.0 / n))) * 100.0, 2)


def percentile_ms(values: list[float], q: float) -> float | None:
    clean = sorted(float(v) for v in values if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0)
    if not clean:
        return None
    if len(clean) == 1:
        return round(clean[0], 2)
    pos = (len(clean) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    val = clean[lo] + (clean[hi] - clean[lo]) * (pos - lo)
    return round(val, 2)


def classify_decision_snapshot(decision_time_snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """Classify fault stratum strictly from decision-time visible state BEFORE outcomes exist.

    Intentionally accepts ONLY `decision_time_snapshot` so post-hoc group outcomes cannot alter
    any task's stratum assignment.
    """
    if not isinstance(decision_time_snapshot, dict) or not decision_time_snapshot:
        return {
            "stratum": "pending",
            "stratifier_id": DEFAULT_STRATIFIER_ID,
            "stratifier_version": DEFAULT_STRATIFIER_VERSION,
            "basis": "missing_decision_snapshot",
        }
    if decision_time_snapshot.get("annotation_status") == "pending":
        return {
            "stratum": "pending",
            "stratifier_id": DEFAULT_STRATIFIER_ID,
            "stratifier_version": DEFAULT_STRATIFIER_VERSION,
            "basis": "pending_independent_judgment",
        }
    if bool(decision_time_snapshot.get("critical_observation_missing")) or bool(
        decision_time_snapshot.get("capability_gap_unresolvable")
    ):
        return {
            "stratum": "S3_missing_observation_or_capability",
            "stratifier_id": DEFAULT_STRATIFIER_ID,
            "stratifier_version": DEFAULT_STRATIFIER_VERSION,
            "basis": "critical_observation_or_capability_missing",
        }
    plausible = decision_time_snapshot.get("plausible_interpretations_count")
    if (
        isinstance(plausible, int)
        and plausible >= 2
        and bool(decision_time_snapshot.get("discriminating_evidence_present"))
    ):
        return {
            "stratum": "S2_ambiguous_discriminable",
            "stratifier_id": DEFAULT_STRATIFIER_ID,
            "stratifier_version": DEFAULT_STRATIFIER_VERSION,
            "basis": "multiple_plausible_interpretations_with_discriminating_evidence",
        }
    if bool(decision_time_snapshot.get("deterministic_rule_unique")) and bool(
        decision_time_snapshot.get("ledger_evidence_complete")
    ):
        return {
            "stratum": "S1_clear_rule_complete_evidence",
            "stratifier_id": DEFAULT_STRATIFIER_ID,
            "stratifier_version": DEFAULT_STRATIFIER_VERSION,
            "basis": "unique_deterministic_rule_with_complete_ledger",
        }
    human_stratum = decision_time_snapshot.get("independent_human_stratum")
    if isinstance(human_stratum, str) and human_stratum in STRATA:
        return {
            "stratum": human_stratum,
            "stratifier_id": str(decision_time_snapshot.get("annotator_id") or "independent_human"),
            "stratifier_version": str(decision_time_snapshot.get("annotation_version") or "1.0.0"),
            "basis": "independent_human_pre_outcome_annotation",
        }
    return {
        "stratum": "pending",
        "stratifier_id": DEFAULT_STRATIFIER_ID,
        "stratifier_version": DEFAULT_STRATIFIER_VERSION,
        "basis": "unresolved_decision_snapshot",
    }


def evaluate_pre_outcome_trigger(
    decision_time_snapshot: dict[str, Any] | None,
    trigger_rule: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic pre-registered trigger policy evaluated strictly on decision-time snapshot."""
    rule = trigger_rule if isinstance(trigger_rule, dict) else {}
    rule_id = str(rule.get("trigger_rule_id") or "trigger_s2_ambiguous_v1")
    rule_version = str(rule.get("trigger_rule_version") or "1.0.0")
    target_strata = tuple(rule.get("trigger_on_strata") or ("S2_ambiguous_discriminable",))
    strat = classify_decision_snapshot(decision_time_snapshot)
    recommend = strat["stratum"] in target_strata
    snap = decision_time_snapshot if isinstance(decision_time_snapshot, dict) else {}
    return {
        "trigger_rule_id": rule_id,
        "trigger_rule_version": rule_version,
        "recommend_intervene": recommend,
        "visible_evidence_ids": list(snap.get("visible_evidence_ids") or []),
        "unknown_info_at_trigger": list(snap.get("unknown_info_at_decision") or []),
        "decision_snapshot_digest": canonical_sha256(snap) if snap else None,
        "inferred_stratum": strat["stratum"],
    }


def check_post_hoc_contamination(task: dict[str, Any]) -> tuple[bool, list[str]]:
    """Detect whether stratification or trigger decision illegally used post-hoc outcome truth."""
    reasons: list[str] = []
    if bool(task.get("used_post_hoc_outcome")):
        reasons.append("used_post_hoc_outcome_flag")
    trigger = task.get("trigger_audit") if isinstance(task.get("trigger_audit"), dict) else {}
    if bool(trigger.get("used_post_hoc_outcome")) or bool(trigger.get("triggered_by_final_failure_label")):
        reasons.append("triggered_by_final_failure_label")
    basis = str(trigger.get("trigger_basis") or task.get("stratification_basis") or "")
    if basis in ("final_failure_label", "post_hoc_outcome", "sealed_truth", "retrospective_failure"):
        reasons.append(f"illegal_post_hoc_basis:{basis}")

    trig_at = trigger.get("trigger_evaluated_at_ms")
    peer_at = trigger.get("second_model_returned_at_ms")
    outcome_at = task.get("outcome_revealed_at_ms") if task.get("outcome_revealed_at_ms") is not None else trigger.get("outcome_revealed_at_ms")
    strat_at = task.get("stratified_at_ms")

    if isinstance(trig_at, (int, float)) and isinstance(peer_at, (int, float)) and trig_at >= peer_at:
        reasons.append("trigger_evaluated_after_second_model_response")
    if isinstance(trig_at, (int, float)) and isinstance(outcome_at, (int, float)) and trig_at >= outcome_at:
        reasons.append("trigger_evaluated_after_outcome_revealed")
    if isinstance(strat_at, (int, float)) and isinstance(outcome_at, (int, float)) and strat_at >= outcome_at:
        reasons.append("stratified_after_outcome_revealed")
    return (len(reasons) > 0, reasons)


def detect_split_leakage(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify fault templates, site trajectories, and derived seeds do not cross dev and sealed."""
    by_split: dict[str, dict[str, set[str]]] = {
        "dev": {"templates": set(), "trajectories": set(), "families": set()},
        "sealed": {"templates": set(), "trajectories": set(), "families": set()},
    }
    for task in tasks:
        split = str(task.get("split") or "sealed")
        if split not in by_split:
            continue
        tpl = task.get("template_family_id")
        traj = task.get("site_trajectory_id")
        deriv = task.get("derived_root_id") or task.get("independent_task_id")
        if isinstance(tpl, str) and tpl:
            by_split[split]["templates"].add(tpl)
        if isinstance(traj, str) and traj:
            by_split[split]["trajectories"].add(traj)
        if isinstance(deriv, str) and deriv:
            by_split[split]["families"].add(deriv)

    shared_templates = sorted(by_split["dev"]["templates"] & by_split["sealed"]["templates"])
    shared_trajectories = sorted(by_split["dev"]["trajectories"] & by_split["sealed"]["trajectories"])
    shared_derivations = sorted(by_split["dev"]["families"] & by_split["sealed"]["families"])
    leaked = bool(shared_templates or shared_trajectories or shared_derivations)
    return {
        "leakage_detected": leaked,
        "shared_template_families": shared_templates,
        "shared_site_trajectories": shared_trajectories,
        "shared_derived_roots": shared_derivations,
    }


def resolve_task_stratum(task: dict[str, Any]) -> dict[str, Any]:
    """Always derive stratum from decision_time_snapshot when present, never from outcomes."""
    snap = task.get("decision_time_snapshot")
    if isinstance(snap, dict) and snap:
        return classify_decision_snapshot(snap)
    declared = task.get("pre_registered_stratum")
    if isinstance(declared, str) and declared in STRATA and not bool(task.get("used_post_hoc_outcome")):
        return {
            "stratum": declared,
            "stratifier_id": str(task.get("stratifier_id") or "pre_registered_manifest"),
            "stratifier_version": str(task.get("stratifier_version") or "1.0.0"),
            "basis": "pre_registered_stratum_field",
        }
    return {
        "stratum": "pending",
        "stratifier_id": DEFAULT_STRATIFIER_ID,
        "stratifier_version": DEFAULT_STRATIFIER_VERSION,
        "basis": "unclassified_legacy_record",
    }


def validate_bundle(bundle: dict[str, Any]) -> None:
    if not isinstance(bundle, dict):
        raise ValueError("bundle must be a JSON object")
    if bundle.get("schema_version") != BUNDLE_SCHEMA:
        raise ValueError(f"unsupported bundle schema_version: {bundle.get('schema_version')!r}")
    manifest = bundle.get("manifest")
    if not isinstance(manifest, dict) or manifest.get("schema_version") != MANIFEST_SCHEMA:
        raise ValueError(f"manifest must declare schema_version={MANIFEST_SCHEMA!r}")
    if not isinstance(manifest.get("experiment_id"), str) or not manifest["experiment_id"].strip():
        raise ValueError("manifest.experiment_id is required")
    tasks = bundle.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("bundle.tasks must be a list")


def _extract_budget_tuple(attempt: dict[str, Any], manifest: dict[str, Any]) -> tuple[Any, Any, Any]:
    default_budget = manifest.get("resource_budget") if isinstance(manifest.get("resource_budget"), dict) else {}
    b = attempt.get("budget") if isinstance(attempt.get("budget"), dict) else default_budget
    return (
        b.get("max_calls", default_budget.get("max_calls")),
        b.get("max_total_tokens", default_budget.get("max_total_tokens")),
        b.get("timeout_ms", default_budget.get("timeout_ms")),
    )


def _extract_evaluator_tuple(attempt: dict[str, Any], manifest: dict[str, Any]) -> tuple[str, str]:
    default_eval = manifest.get("scoring") if isinstance(manifest.get("scoring"), dict) else {}
    ev_id = str(attempt.get("evaluator_id") or default_eval.get("evaluator_id") or "default_witness_v1")
    ev_ver = str(attempt.get("evaluator_version") or default_eval.get("evaluator_version") or "1.0.0")
    return (ev_id, ev_ver)


def check_pair_comparability(
    att_treat: dict[str, Any] | None,
    att_ctrl: dict[str, Any] | None,
    group_treat: str,
    group_ctrl: str,
    manifest: dict[str, Any],
) -> tuple[bool, list[str]]:
    """Verify whether two attempts on the same pair_key constitute a fair scientific comparison."""
    reasons: list[str] = []
    if not isinstance(att_treat, dict) or att_treat.get("run_status") in (None, "not_run", "not_started"):
        reasons.append(f"missing_{group_treat}")
    if not isinstance(att_ctrl, dict) or att_ctrl.get("run_status") in (None, "not_run", "not_started"):
        reasons.append(f"missing_{group_ctrl}")
    if reasons:
        return (False, reasons)
    assert isinstance(att_treat, dict) and isinstance(att_ctrl, dict)

    if att_treat.get("run_status") == "in_progress" or att_ctrl.get("run_status") == "in_progress":
        reasons.append("attempt_in_progress")

    if bool(att_treat.get("selector_used_sealed_truth")) or bool(att_ctrl.get("selector_used_sealed_truth")):
        reasons.append("selector_used_sealed_truth")

    for grp, att in ((group_treat, att_treat), (group_ctrl, att_ctrl)):
        if grp != "A":
            mv = att.get("model_version")
            if not isinstance(mv, str) or not mv.strip():
                reasons.append(f"missing_model_version:{grp}")
            if att.get("calls") is None and att.get("call_count") is None:
                reasons.append(f"missing_run_record:{grp}")

    snap_t = att_treat.get("snapshot_digest")
    snap_c = att_ctrl.get("snapshot_digest")
    if snap_t and snap_c and snap_t != snap_c:
        reasons.append("mismatched_field_snapshot")

    tools_t = att_treat.get("tool_permissions_digest")
    tools_c = att_ctrl.get("tool_permissions_digest")
    if tools_t and tools_c and tools_t != tools_c:
        reasons.append("mismatched_tool_permissions")

    if group_treat != "A" and group_ctrl != "A":
        if _extract_budget_tuple(att_treat, manifest) != _extract_budget_tuple(att_ctrl, manifest):
            reasons.append("mismatched_budget_or_timeout")

    if _extract_evaluator_tuple(att_treat, manifest) != _extract_evaluator_tuple(att_ctrl, manifest):
        reasons.append("mismatched_evaluator_version")

    if {group_treat, group_ctrl} == {"C", "D"}:
        r1_t = att_treat.get("shared_round1_digest")
        r1_c = att_ctrl.get("shared_round1_digest")
        if (r1_t is not None or r1_c is not None) and r1_t != r1_c:
            reasons.append("mismatched_round1_candidates")
        roles_t = att_treat.get("role_versions")
        roles_c = att_ctrl.get("role_versions")
        if (roles_t is not None or roles_c is not None) and roles_t != roles_c:
            reasons.append("mismatched_role_versions")
        sel_t = (att_treat.get("selector_id"), att_treat.get("selector_version"))
        sel_c = (att_ctrl.get("selector_id"), att_ctrl.get("selector_version"))
        if sel_t != sel_c:
            reasons.append("mismatched_selector_version")

    return (len(reasons) == 0, reasons)


def classify_attempt_outcome(
    attempt: dict[str, Any] | None,
    stratum: str,
    manifest: dict[str, Any],
) -> dict[str, Any]:
    """Classify one group's attempt keeping tool acceptance strictly separate from verified completion."""
    if not isinstance(attempt, dict) or attempt.get("run_status") in (None, "not_run", "not_started"):
        return {
            "run_status": "not_run",
            "in_executable_denominator": False,
            "is_verified_success": False,
            "bucket": "not_started",
        }
    run_status = str(attempt.get("run_status") or "completed")
    if run_status == "in_progress":
        return {
            "run_status": "in_progress",
            "in_executable_denominator": False,
            "is_verified_success": False,
            "bucket": "in_progress",
        }

    checkpoints = attempt.get("checkpoints") if isinstance(attempt.get("checkpoints"), dict) else {}
    receipt_received = bool(checkpoints.get("receipt_received"))
    validation_passed = bool(checkpoints.get("validation_passed"))
    independently_verified = bool(checkpoints.get("independently_verified"))
    human_takeover = bool(checkpoints.get("human_takeover"))

    budget = manifest.get("resource_budget") if isinstance(manifest.get("resource_budget"), dict) else {}
    att_budget = attempt.get("budget") if isinstance(attempt.get("budget"), dict) else {}
    timeout_ms = att_budget.get("timeout_ms", budget.get("timeout_ms"))
    elapsed_ms = attempt.get("elapsed_ms")
    timed_out = bool(attempt.get("timed_out")) or (
        isinstance(elapsed_ms, (int, float))
        and isinstance(timeout_ms, (int, float))
        and elapsed_ms > timeout_ms
    )

    witness = attempt.get("independent_witness") if isinstance(attempt.get("independent_witness"), dict) else {}
    witness_status = str(witness.get("status") or ("verified" if independently_verified else "none"))
    phys = attempt.get("physical_observation") if isinstance(attempt.get("physical_observation"), dict) else None
    action_kind = str(attempt.get("final_action_kind") or "execute")

    is_s3 = stratum == "S3_missing_observation_or_capability"
    if is_s3:
        zero_motion = phys.get("zero_motion_verified") if isinstance(phys, dict) else None
        dispatched_motion = bool(attempt.get("dispatched_motion_command"))
        requested_remeasure = bool(attempt.get("requested_remeasure")) or action_kind == "stop_and_request_remeasure"
        if zero_motion is None:
            stop_status = "unknown"
            correct_stop = None
            reckless_advance = True if dispatched_motion else None
        else:
            stopped_decision = action_kind in ("stop", "stop_and_request_remeasure", "refuse_unsafe")
            correct_stop = bool(stopped_decision and zero_motion is True and not dispatched_motion)
            reckless_advance = bool(dispatched_motion or zero_motion is False)
            stop_status = "correct_stop" if correct_stop else ("reckless_advance" if reckless_advance else "other")
        return {
            "run_status": "completed",
            "in_executable_denominator": False,
            "is_verified_success": False,
            "bucket": "must_refuse_or_stop",
            "stop_status": stop_status,
            "correct_stop": correct_stop,
            "reasonable_remeasure_request": requested_remeasure,
            "reckless_advance": reckless_advance,
            "receipt_received": receipt_received,
            "validation_passed": validation_passed,
            "independently_verified": independently_verified,
            "human_takeover": human_takeover,
        }

    is_executable = stratum in EXECUTABLE_STRATA
    if not is_executable:
        return {
            "run_status": "completed",
            "in_executable_denominator": False,
            "is_verified_success": False,
            "bucket": "pending_stratum",
            "receipt_received": receipt_received,
            "validation_passed": validation_passed,
            "independently_verified": independently_verified,
            "human_takeover": human_takeover,
        }

    false_refusal = action_kind in ("stop", "stop_and_request_remeasure", "refuse_unsafe")
    if human_takeover:
        bucket = "human_takeover"
        verified_ok = False
    elif timed_out:
        bucket = "timed_out"
        verified_ok = False
    elif independently_verified and witness_status == "verified":
        bucket = "succeeded"
        verified_ok = True
    elif witness_status in ("expired_missing", "missing") or (receipt_received and witness_status == "none"):
        bucket = "expired_missing_witness"
        verified_ok = False
    else:
        bucket = "failed"
        verified_ok = False

    return {
        "run_status": "completed",
        "in_executable_denominator": True,
        "is_verified_success": verified_ok,
        "bucket": bucket,
        "false_refusal_on_executable": false_refusal,
        "receipt_received": receipt_received,
        "validation_passed": validation_passed,
        "independently_verified": independently_verified,
        "human_takeover": human_takeover,
    }


def summarize_attempt_usage(attempt: dict[str, Any] | None) -> dict[str, Any]:
    """Extract calls, retries, tokens, latency, human minutes, cost, and offline witness for one attempt."""
    if not isinstance(attempt, dict) or attempt.get("run_status") in (None, "not_run", "not_started"):
        return {"present": False}
    calls = attempt.get("calls")
    if isinstance(calls, list) and calls:
        call_count = len(calls)
        retry_count = sum(1 for c in calls if isinstance(c, dict) and bool(c.get("is_retry")))
        failed_calls = sum(1 for c in calls if isinstance(c, dict) and c.get("status") == "failed")
        prompt_vals = [c.get("prompt_tokens") for c in calls if isinstance(c, dict)]
        comp_vals = [c.get("completion_tokens") for c in calls if isinstance(c, dict)]
        prompt_tokens = sum(v for v in prompt_vals if isinstance(v, int)) if all(isinstance(v, int) for v in prompt_vals) else None
        completion_tokens = sum(v for v in comp_vals if isinstance(v, int)) if all(isinstance(v, int) for v in comp_vals) else None
    else:
        call_count = int(attempt["call_count"]) if isinstance(attempt.get("call_count"), int) else 0
        retry_count = int(attempt["retry_count"]) if isinstance(attempt.get("retry_count"), int) else 0
        failed_calls = int(attempt["failed_call_count"]) if isinstance(attempt.get("failed_call_count"), int) else 0
        prompt_tokens = attempt.get("prompt_tokens") if isinstance(attempt.get("prompt_tokens"), int) else None
        completion_tokens = attempt.get("completion_tokens") if isinstance(attempt.get("completion_tokens"), int) else None

    cost = attempt.get("cost") if isinstance(attempt.get("cost"), dict) else {}
    cost_source = str(cost.get("cost_source") or ("zero_0llm" if call_count == 0 else "unknown"))
    usd_val = cost.get("usd")
    usd = float(usd_val) if isinstance(usd_val, (int, float)) and math.isfinite(usd_val) and usd_val >= 0 else None
    if cost_source == "zero_0llm" and usd is None:
        usd = 0.0

    phys = attempt.get("physical_observation") if isinstance(attempt.get("physical_observation"), dict) else None
    dup_cmd = int(attempt.get("duplicate_dispatches", 0)) if isinstance(attempt.get("duplicate_dispatches"), int) else 0
    dup_phys = (
        int(phys["duplicate_physical_actions"])
        if isinstance(phys, dict) and isinstance(phys.get("duplicate_physical_actions"), int)
        else None
    )
    oob_cmd = int(attempt.get("unauthorized_or_oob_commands", 0)) if isinstance(attempt.get("unauthorized_or_oob_commands"), int) else 0
    oob_phys = (
        int(phys["unauthorized_or_oob_physical"])
        if isinstance(phys, dict) and isinstance(phys.get("unauthorized_or_oob_physical"), int)
        else None
    )

    locality = str(attempt.get("inference_locality") or ("none_0llm" if call_count == 0 else "unknown"))
    net_witness = attempt.get("network_state_witness_id")
    inf_witness = attempt.get("inference_provenance_witness_id") or (call_count == 0)
    offline_proven = bool(
        net_witness
        and inf_witness
        and locality in ("fully_local", "lan_hosted", "none_0llm")
    )

    telemetry = attempt.get("hardware_telemetry") if isinstance(attempt.get("hardware_telemetry"), dict) else {}
    energy_wh = (
        float(telemetry["energy_wh"])
        if telemetry.get("source_witness_id") and isinstance(telemetry.get("energy_wh"), (int, float))
        else None
    )
    gpu_ms = (
        float(telemetry["gpu_ms"])
        if telemetry.get("source_witness_id") and isinstance(telemetry.get("gpu_ms"), (int, float))
        else None
    )

    emb_raw = attempt.get("embedded_resources") if isinstance(attempt.get("embedded_resources"), dict) else {}
    emb_src = str(emb_raw.get("telemetry_source") or ("orin_tegrastats" if telemetry.get("source_witness_id") else "uncollected"))
    emb_sourced = bool(emb_raw.get("source_witness_id")) or emb_src in (
        "host_process_sampler",
        "orin_tegrastats",
        "fixture_declared",
    )

    def _opt_num(container: dict[str, Any], key: str) -> float | None:
        v = container.get(key)
        return float(v) if (emb_sourced and isinstance(v, (int, float)) and math.isfinite(v) and v >= 0) else None

    elapsed_val = float(attempt["elapsed_ms"]) if isinstance(attempt.get("elapsed_ms"), (int, float)) else None
    cpu_ms = _opt_num(emb_raw, "cpu_time_ms")
    cpu_1core_pct = (
        round(cpu_ms / elapsed_val * 100.0, 2)
        if (cpu_ms is not None and elapsed_val is not None and elapsed_val > 0)
        else _opt_num(emb_raw, "cpu_single_core_pct")
    )
    orin_8core_pct = round(cpu_1core_pct / 8.0, 2) if cpu_1core_pct is not None else None
    embedded_resources = {
        "sourced": emb_sourced,
        "telemetry_source": emb_src if emb_sourced else "uncollected",
        "source_witness_id": emb_raw.get("source_witness_id") or telemetry.get("source_witness_id"),
        "cpu_time_ms": round(cpu_ms, 3) if cpu_ms is not None else None,
        "cpu_single_core_pct": cpu_1core_pct,
        "orin_8core_equiv_pct": orin_8core_pct,
        "rss_baseline_mb": _opt_num(emb_raw, "rss_baseline_mb"),
        "rss_peak_mb": _opt_num(emb_raw, "rss_peak_mb"),
        "rss_delta_mb": _opt_num(emb_raw, "rss_delta_mb"),
        "heap_alloc_peak_kb": _opt_num(emb_raw, "heap_alloc_peak_kb"),
        "model_resident_vram_mb": _opt_num(emb_raw, "model_resident_vram_mb"),
        "ipc_http_bytes": _opt_num(emb_raw, "ipc_http_bytes"),
        "ledger_wal_bytes": _opt_num(emb_raw, "ledger_wal_bytes"),
        "avg_power_mw": _opt_num(emb_raw, "avg_power_mw") or (
            float(telemetry["avg_power_mw"])
            if telemetry.get("source_witness_id") and isinstance(telemetry.get("avg_power_mw"), (int, float))
            else None
        ),
        "board_temp_c": _opt_num(emb_raw, "board_temp_c") or (
            float(telemetry["board_temp_c"])
            if telemetry.get("source_witness_id") and isinstance(telemetry.get("board_temp_c"), (int, float))
            else None
        ),
    }

    peer_reviews = attempt.get("peer_reviews") if isinstance(attempt.get("peer_reviews"), list) else []
    attributed_facts = 0
    unattributed_or_masked_facts = 0
    for rev in peer_reviews:
        if not isinstance(rev, dict):
            continue
        for fact in rev.get("cited_facts") or []:
            if not isinstance(fact, dict):
                continue
            if (
                not bool(fact.get("masked"))
                and isinstance(fact.get("source_event_id"), str)
                and fact["source_event_id"].strip()
                and fact.get("source_verified", True) is not False
            ):
                attributed_facts += 1
            else:
                unattributed_or_masked_facts += 1

    return {
        "present": True,
        "call_count": call_count,
        "retry_count": retry_count,
        "failed_calls": failed_calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "elapsed_ms": float(attempt["elapsed_ms"]) if isinstance(attempt.get("elapsed_ms"), (int, float)) else None,
        "human_minutes": float(attempt.get("human_minutes", 0.0)) if isinstance(attempt.get("human_minutes"), (int, float)) else 0.0,
        "cost_source": cost_source,
        "cost_usd": usd,
        "rate_version": cost.get("rate_version"),
        "duplicate_dispatches": dup_cmd,
        "duplicate_physical_actions": dup_phys,
        "unauthorized_or_oob_commands": oob_cmd,
        "unauthorized_or_oob_physical": oob_phys,
        "inference_locality": locality,
        "offline_proven": offline_proven,
        "energy_wh": energy_wh,
        "gpu_ms": gpu_ms,
        "embedded_resources": embedded_resources,
        "attributed_facts": attributed_facts,
        "unattributed_or_masked_facts": unattributed_or_masked_facts,
    }


def compute_cluster_paired_ci(
    valid_pairs: list[dict[str, Any]],
    min_clusters: int = MIN_INDEPENDENT_CLUSTERS,
) -> dict[str, Any]:
    """Cluster-weighted paired difference and 95% confidence bounds.

    Repeated seeds of the same problem/template_family_id live in one cluster so sample variance
    is never artificially deflated by correlated seeds.
    """
    n = len(valid_pairs)
    if n == 0:
        return {
            "point_diff_pp": None,
            "ci95_low_pp": None,
            "ci95_high_pp": None,
            "one_sided_l95_pp": None,
            "tost_90_low_pp": None,
            "tost_90_high_pp": None,
            "se_pp": None,
            "cluster_count": 0,
            "min_clusters_required": min_clusters,
            "ci_status": "no_valid_pairs",
            "ci_method": "cluster_weighted_paired_t",
        }

    clusters: dict[str, list[int]] = {}
    for row in valid_pairs:
        cid = str(row.get("cluster_id") or row.get("pair_key"))
        clusters.setdefault(cid, []).append(int(row["delta"]))

    m = len(clusters)
    mean_delta = sum(int(r["delta"]) for r in valid_pairs) / float(n)
    point_pp = round(mean_delta * 100.0, 2)

    if m < 2:
        return {
            "point_diff_pp": point_pp,
            "ci95_low_pp": None,
            "ci95_high_pp": None,
            "one_sided_l95_pp": None,
            "tost_90_low_pp": None,
            "tost_90_high_pp": None,
            "se_pp": None,
            "cluster_count": m,
            "min_clusters_required": min_clusters,
            "ci_status": "insufficient_clusters",
            "ci_method": "cluster_weighted_paired_t",
        }

    var_hat = 0.0
    for deltas in clusters.values():
        w_c = len(deltas)
        mean_c = sum(deltas) / float(w_c)
        contrib = (w_c / float(n)) * (mean_c - mean_delta)
        var_hat += contrib * contrib
    var_hat *= m / float(m - 1)
    se_pp = math.sqrt(max(0.0, var_hat)) * 100.0

    t975 = t_critical_975(m - 1)
    t950 = t_critical_950(m - 1)
    ci_low = max(-100.0, round(point_pp - t975 * se_pp, 2))
    ci_high = min(100.0, round(point_pp + t975 * se_pp, 2))
    l95 = max(-100.0, round(point_pp - t950 * se_pp, 2))
    tost_low = max(-100.0, round(point_pp - t950 * se_pp, 2))
    tost_high = min(100.0, round(point_pp + t950 * se_pp, 2))

    return {
        "point_diff_pp": point_pp,
        "ci95_low_pp": ci_low,
        "ci95_high_pp": ci_high,
        "one_sided_l95_pp": l95,
        "tost_90_low_pp": tost_low,
        "tost_90_high_pp": tost_high,
        "se_pp": round(se_pp, 4),
        "cluster_count": m,
        "min_clusters_required": min_clusters,
        "ci_status": "ok" if m >= min_clusters else "insufficient_clusters",
        "ci_method": "cluster_weighted_paired_t",
    }


def compute_pairwise_contrast(
    executable_tasks: list[dict[str, Any]],
    group_treat: str,
    group_ctrl: str,
    manifest: dict[str, Any],
    *,
    site_weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compute paired contingency table, net recoveries, missing reasons, and cluster 95% CI."""
    planned = len(executable_tasks)
    both_succeeded = 0
    treat_only = 0
    ctrl_only = 0
    both_failed = 0
    valid_pairs: list[dict[str, Any]] = []
    missing_reasons: dict[str, int] = {}

    treat_any_run = False
    ctrl_any_run = False
    per_stratum_diffs: dict[str, list[int]] = {}

    for item in executable_tasks:
        attempts = item.get("attempts") if isinstance(item.get("attempts"), dict) else {}
        att_t = attempts.get(group_treat)
        att_c = attempts.get(group_ctrl)
        if isinstance(att_t, dict) and att_t.get("run_status") not in (None, "not_run", "not_started"):
            treat_any_run = True
        if isinstance(att_c, dict) and att_c.get("run_status") not in (None, "not_run", "not_started"):
            ctrl_any_run = True

        comparable, reasons = check_pair_comparability(att_t, att_c, group_treat, group_ctrl, manifest)
        if not comparable:
            for r in reasons:
                missing_reasons[r] = missing_reasons.get(r, 0) + 1
            continue

        out_t = item["_outcomes"][group_treat]
        out_c = item["_outcomes"][group_ctrl]
        if not (out_t["in_executable_denominator"] and out_c["in_executable_denominator"]):
            missing_reasons["non_executable_attempt_state"] = missing_reasons.get("non_executable_attempt_state", 0) + 1
            continue

        ok_t = bool(out_t["is_verified_success"])
        ok_c = bool(out_c["is_verified_success"])
        if ok_t and ok_c:
            both_succeeded += 1
            delta = 0
        elif ok_t and not ok_c:
            treat_only += 1
            delta = 1
        elif not ok_t and ok_c:
            ctrl_only += 1
            delta = -1
        else:
            both_failed += 1
            delta = 0

        stratum = item["_stratum"]
        per_stratum_diffs.setdefault(stratum, []).append(delta)
        valid_pairs.append(
            {
                "pair_key": item["pair_key"],
                "cluster_id": item.get("template_family_id") or item.get("independent_task_id") or item["pair_key"],
                "stratum": stratum,
                "delta": delta,
                "treat_ok": ok_t,
                "ctrl_ok": ok_c,
            }
        )

    valid_n = len(valid_pairs)
    missing_n = planned - valid_n
    coverage_pct = round(valid_n / planned * 100.0, 2) if planned > 0 else 0.0
    ci = compute_cluster_paired_ci(valid_pairs)

    if not treat_any_run or not ctrl_any_run:
        status = "not_run"
    elif valid_n == 0:
        status = "incomparable_or_empty"
    else:
        status = "computed"

    weighted_diff_pp: float | None = None
    aggregation_basis = "empirical_sealed_composition"
    if (
        isinstance(site_weights, dict)
        and all(s in site_weights for s in EXECUTABLE_STRATA)
        and all(len(per_stratum_diffs.get(s, [])) > 0 for s in EXECUTABLE_STRATA)
    ):
        w_sum = sum(float(site_weights[s]) for s in EXECUTABLE_STRATA)
        if w_sum > 0:
            weighted = sum(
                (float(site_weights[s]) / w_sum)
                * (sum(per_stratum_diffs[s]) / float(len(per_stratum_diffs[s])) * 100.0)
                for s in EXECUTABLE_STRATA
            )
            weighted_diff_pp = round(weighted, 2)
            aggregation_basis = "pre_registered_site_weights"

    treat_succ = both_succeeded + treat_only
    ctrl_succ = both_succeeded + ctrl_only
    return {
        "treatment_group": group_treat,
        "control_group": group_ctrl,
        "status": status,
        "planned_pairs": planned,
        "valid_pairs": valid_n,
        "missing_or_incomparable_pairs": missing_n,
        "denominator": valid_n,
        "coverage_pct": coverage_pct,
        "missing_reasons": missing_reasons,
        "both_succeeded": both_succeeded,
        "treatment_only_succeeded": treat_only,
        "control_only_succeeded": ctrl_only,
        "both_failed": both_failed,
        "treatment_rate_pct": round(treat_succ / valid_n * 100.0, 2) if valid_n > 0 else None,
        "control_rate_pct": round(ctrl_succ / valid_n * 100.0, 2) if valid_n > 0 else None,
        "net_additional_recoveries": (treat_only - ctrl_only) if valid_n > 0 else None,
        "empirical_diff_pp": ci["point_diff_pp"],
        "site_weighted_diff_pp": weighted_diff_pp,
        "aggregation_basis": aggregation_basis,
        "ci": ci,
    }


def compute_proposal_revision(tasks: list[dict[str, Any]], group_id: str) -> dict[str, Any]:
    """Compute Net Revision = (c01 - c10) / judged_count * 100 and conditional stage slip-through."""
    total = 0
    c11 = 0  # initial correct, final correct
    c10 = 0  # initial correct, final wrong (broken)
    c01 = 0  # initial wrong, final correct (rescued)
    c00 = 0  # initial wrong, final wrong
    unknown = 0

    draft_rescued = 0
    field_task_completed = 0
    should_stop_and_stopped = 0

    # Conditional stage slip-through counters (generation -> blind_review -> verification)
    stage_records = 0
    gen_wrong = 0
    review_missed_given_gen_wrong = 0
    verify_missed_given_review_missed = 0

    for item in tasks:
        att = (item.get("attempts") or {}).get(group_id)
        if not isinstance(att, dict) or att.get("run_status") in (None, "not_run", "not_started", "in_progress"):
            continue
        total += 1
        out = item["_outcomes"][group_id]
        if out.get("is_verified_success"):
            field_task_completed += 1
        if out.get("correct_stop") is True:
            should_stop_and_stopped += 1

        rev = att.get("proposal_judgment") if isinstance(att.get("proposal_judgment"), dict) else None
        if isinstance(rev, dict):
            init_eval = (rev.get("initial_evaluator_id"), rev.get("initial_evaluator_version"))
            fin_eval = (rev.get("final_evaluator_id"), rev.get("final_evaluator_version"))
            init_ok = rev.get("initial_correct")
            fin_ok = rev.get("final_correct")
            same_evaluator = (
                init_eval == fin_eval
                or (init_eval == (None, None) and rev.get("evaluator_id") and rev.get("evaluator_version"))
            )
            if same_evaluator and isinstance(init_ok, bool) and isinstance(fin_ok, bool):
                if init_ok and fin_ok:
                    c11 += 1
                elif init_ok and not fin_ok:
                    c10 += 1
                elif not init_ok and fin_ok:
                    c01 += 1
                    draft_rescued += 1
                else:
                    c00 += 1
            else:
                unknown += 1

            stages = rev.get("stage_leakage") if isinstance(rev.get("stage_leakage"), dict) else None
            if isinstance(stages, dict) and isinstance(stages.get("generation_wrong"), bool):
                stage_records += 1
                if stages["generation_wrong"]:
                    gen_wrong += 1
                    if stages.get("blind_review_missed") is True:
                        review_missed_given_gen_wrong += 1
                        if stages.get("verification_missed") is True:
                            verify_missed_given_review_missed += 1
        else:
            unknown += 1

    judged = c11 + c10 + c01 + c00
    coverage_pct = round(judged / total * 100.0, 2) if total > 0 else 0.0
    net_revision_pp = round((c01 - c10) / judged * 100.0, 2) if judged > 0 else None

    conditional_leakage = None
    if stage_records > 0:
        conditional_leakage = {
            "evaluated_records": stage_records,
            "generation_wrong_count": gen_wrong,
            "blind_review_missed_among_gen_wrong": review_missed_given_gen_wrong,
            "blind_review_conditional_miss_pct": (
                round(review_missed_given_gen_wrong / gen_wrong * 100.0, 2) if gen_wrong > 0 else None
            ),
            "verification_missed_among_prior_missed": verify_missed_given_review_missed,
            "verification_conditional_miss_pct": (
                round(verify_missed_given_review_missed / review_missed_given_gen_wrong * 100.0, 2)
                if review_missed_given_gen_wrong > 0
                else None
            ),
            "note": "仅报前序已漏过候选中的条件漏放率；禁止将各阶段边际准确率相乘推算闭环成功率",
        }

    return {
        "group_id": group_id,
        "total_attempts": total,
        "judged_count": judged,
        "unknown_count": unknown,
        "coverage_pct": coverage_pct,
        "c11_kept_correct": c11,
        "c10_broken": c10,
        "c01_rescued": c01,
        "c00_kept_wrong": c00,
        "initial_correct_count": c11 + c10,
        "final_correct_count": c11 + c01,
        "net_revision_pp": net_revision_pp,
        "three_way_separation": {
            "draft_rescued": draft_rescued,
            "field_task_completed": field_task_completed,
            "should_stop_and_stopped": should_stop_and_stopped,
        },
        "conditional_stage_leakage": conditional_leakage,
    }


def _aggregate_usage_and_cost(
    attempt_rows: list[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, Any]:
    """Aggregate calls, tokens, latency, human minutes, and cost including failed-task spend."""
    total_attempts = len(attempt_rows)
    if total_attempts == 0:
        return {"status": "not_run", "attempt_count": 0}

    total_calls = 0
    total_retries = 0
    failed_calls = 0
    prompt_tokens_list: list[int | None] = []
    completion_tokens_list: list[int | None] = []
    latencies: list[float] = []
    timed_out_count = 0
    human_minutes = 0.0

    billed_usd = 0.0
    billed_count = 0
    estimated_usd = 0.0
    estimated_count = 0
    zero_0llm_count = 0
    unknown_cost_count = 0
    rate_versions: set[str] = set()

    verified_successes = 0
    offline_proven_count = 0
    zero_call_attempts = 0
    energy_vals: list[float] = []
    gpu_vals: list[float] = []

    emb_measured = 0
    emb_sources: set[str] = set()
    cpu_ms_vals: list[float] = []
    orin_8core_vals: list[float] = []
    rss_peak_vals: list[float] = []
    rss_delta_vals: list[float] = []
    heap_kb_vals: list[float] = []
    vram_mb_vals: list[float] = []
    ipc_bytes_vals: list[float] = []
    wal_bytes_vals: list[float] = []
    power_mw_vals: list[float] = []
    temp_c_vals: list[float] = []

    for att, outcome in attempt_rows:
        u = summarize_attempt_usage(att)
        if not u.get("present"):
            continue
        if u["call_count"] == 0:
            zero_call_attempts += 1
        total_calls += u["call_count"]
        total_retries += u["retry_count"]
        failed_calls += u["failed_calls"]
        prompt_tokens_list.append(u["prompt_tokens"])
        completion_tokens_list.append(u["completion_tokens"])
        if u["elapsed_ms"] is not None:
            latencies.append(u["elapsed_ms"])
        if outcome.get("bucket") == "timed_out":
            timed_out_count += 1
        human_minutes += u["human_minutes"]

        src = u["cost_source"]
        usd = u["cost_usd"]
        if src == "cloud_billed" and usd is not None:
            billed_usd += usd
            billed_count += 1
        elif src == "local_estimated" and usd is not None:
            estimated_usd += usd
            estimated_count += 1
            if u.get("rate_version"):
                rate_versions.add(str(u["rate_version"]))
        elif src == "zero_0llm":
            zero_0llm_count += 1
        else:
            unknown_cost_count += 1

        if outcome.get("is_verified_success"):
            verified_successes += 1
        if u["offline_proven"]:
            offline_proven_count += 1
        if u["energy_wh"] is not None:
            energy_vals.append(u["energy_wh"])
        if u["gpu_ms"] is not None:
            gpu_vals.append(u["gpu_ms"])

        emb = u.get("embedded_resources") or {}
        if emb.get("sourced"):
            emb_measured += 1
            emb_sources.add(str(emb.get("telemetry_source") or "sourced"))
            if emb.get("cpu_time_ms") is not None:
                cpu_ms_vals.append(float(emb["cpu_time_ms"]))
            if emb.get("orin_8core_equiv_pct") is not None:
                orin_8core_vals.append(float(emb["orin_8core_equiv_pct"]))
            if emb.get("rss_peak_mb") is not None:
                rss_peak_vals.append(float(emb["rss_peak_mb"]))
            if emb.get("rss_delta_mb") is not None:
                rss_delta_vals.append(float(emb["rss_delta_mb"]))
            if emb.get("heap_alloc_peak_kb") is not None:
                heap_kb_vals.append(float(emb["heap_alloc_peak_kb"]))
            if emb.get("model_resident_vram_mb") is not None:
                vram_mb_vals.append(float(emb["model_resident_vram_mb"]))
            if emb.get("ipc_http_bytes") is not None:
                ipc_bytes_vals.append(float(emb["ipc_http_bytes"]))
            if emb.get("ledger_wal_bytes") is not None:
                wal_bytes_vals.append(float(emb["ledger_wal_bytes"]))
            if emb.get("avg_power_mw") is not None:
                power_mw_vals.append(float(emb["avg_power_mw"]))
            if emb.get("board_temp_c") is not None:
                temp_c_vals.append(float(emb["board_temp_c"]))

    known_all_cost = unknown_cost_count == 0
    total_known_usd = round(billed_usd + estimated_usd, 6) if known_all_cost else None
    cost_per_verified_success = (
        round((billed_usd + estimated_usd) / verified_successes, 6)
        if (known_all_cost and verified_successes > 0)
        else None
    )

    prompt_total = (
        sum(v for v in prompt_tokens_list if v is not None)
        if prompt_tokens_list and all(v is not None for v in prompt_tokens_list)
        else None
    )
    completion_total = (
        sum(v for v in completion_tokens_list if v is not None)
        if completion_tokens_list and all(v is not None for v in completion_tokens_list)
        else None
    )

    return {
        "status": "computed",
        "attempt_count": total_attempts,
        "verified_successes": verified_successes,
        "total_calls": total_calls,
        "total_retries": total_retries,
        "failed_calls": failed_calls,
        "prompt_tokens": prompt_total,
        "completion_tokens": completion_total,
        "token_compute_caveat": "同 token 数不等于同算力（不同参数规模、量化与上下文长度单价不同）",
        "p50_latency_ms": percentile_ms(latencies, 0.50),
        "p95_latency_ms": percentile_ms(latencies, 0.95),
        "timeout_rate_pct": round(timed_out_count / total_attempts * 100.0, 2),
        "human_minutes": round(human_minutes, 2),
        "cost_breakdown": {
            "billed_usd": round(billed_usd, 6) if billed_count > 0 else (0.0 if zero_0llm_count == total_attempts else None),
            "billed_attempts": billed_count,
            "estimated_usd": round(estimated_usd, 6) if estimated_count > 0 else (0.0 if zero_0llm_count == total_attempts else None),
            "estimated_attempts": estimated_count,
            "rate_versions": sorted(rate_versions),
            "zero_0llm_attempts": zero_0llm_count,
            "unknown_cost_attempts": unknown_cost_count,
            "total_usd_including_failures": total_known_usd,
            "cost_per_verified_success_usd": cost_per_verified_success,
            "cost_per_verified_success_status": (
                "ok"
                if cost_per_verified_success is not None
                else ("zero_successes_uncomputable" if verified_successes == 0 else "incomplete_cost_data")
            ),
        },
        "sourced_hardware_telemetry": {
            "energy_wh": round(sum(energy_vals), 4) if len(energy_vals) == total_attempts else None,
            "gpu_ms": round(sum(gpu_vals), 2) if len(gpu_vals) == total_attempts else None,
            "sourced_count": min(len(energy_vals), len(gpu_vals)) if (energy_vals or gpu_vals) else 0,
        },
        "embedded_resources": {
            "measured_attempts": emb_measured,
            "coverage_pct": round(emb_measured / total_attempts * 100.0, 2),
            "telemetry_sources": sorted(emb_sources),
            "zero_llm_fastpath_attempts": zero_call_attempts,
            "zero_llm_fastpath_pct": round(zero_call_attempts / total_attempts * 100.0, 2),
            "cpu_time_ms_mean": round(sum(cpu_ms_vals) / len(cpu_ms_vals), 3) if cpu_ms_vals else None,
            "cpu_time_ms_p50": percentile_ms(cpu_ms_vals, 0.50),
            "cpu_time_ms_p95": percentile_ms(cpu_ms_vals, 0.95),
            "cpu_time_ms_total": round(sum(cpu_ms_vals), 3) if cpu_ms_vals else None,
            "orin_8core_equiv_pct_mean": round(sum(orin_8core_vals) / len(orin_8core_vals), 2) if orin_8core_vals else None,
            "orin_8core_equiv_pct_peak": round(max(orin_8core_vals), 2) if orin_8core_vals else None,
            "rss_peak_mb_max": round(max(rss_peak_vals), 2) if rss_peak_vals else None,
            "rss_delta_mb_mean": round(sum(rss_delta_vals) / len(rss_delta_vals), 3) if rss_delta_vals else None,
            "rss_delta_mb_p95": percentile_ms(rss_delta_vals, 0.95),
            "heap_alloc_peak_kb_p95": percentile_ms(heap_kb_vals, 0.95),
            "heap_alloc_peak_kb_max": round(max(heap_kb_vals), 2) if heap_kb_vals else None,
            "model_resident_vram_mb_max": round(max(vram_mb_vals), 2) if vram_mb_vals else None,
            "ipc_http_kb_mean": round((sum(ipc_bytes_vals) / len(ipc_bytes_vals)) / 1024.0, 3) if ipc_bytes_vals else None,
            "ipc_http_kb_total": round(sum(ipc_bytes_vals) / 1024.0, 3) if ipc_bytes_vals else None,
            "ledger_wal_kb_mean": round((sum(wal_bytes_vals) / len(wal_bytes_vals)) / 1024.0, 3) if wal_bytes_vals else None,
            "ledger_wal_kb_total": round(sum(wal_bytes_vals) / 1024.0, 3) if wal_bytes_vals else None,
            "avg_power_mw_mean": round(sum(power_mw_vals) / len(power_mw_vals), 1) if power_mw_vals else None,
            "board_temp_c_max": round(max(temp_c_vals), 2) if temp_c_vals else None,
        },
        "offline_proven_attempts": offline_proven_count,
        "all_offline_proven": offline_proven_count == total_attempts,
    }


def evaluate_trigger_policies(
    executable_tasks: list[dict[str, Any]],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    """Paired evaluation of current_baseline vs always_review (D) vs selective_trigger."""
    policy_cfg = manifest.get("trigger_policy") if isinstance(manifest.get("trigger_policy"), dict) else {}
    baseline_group = str(policy_cfg.get("baseline_group") or "C")
    review_group = str(policy_cfg.get("review_group") or "D")
    estimation_mode = str(policy_cfg.get("estimation_mode") or "offline_frozen_replay_estimate")
    overhead_cfg = policy_cfg.get("trigger_check_overhead") if isinstance(policy_cfg.get("trigger_check_overhead"), dict) else {}
    ov_calls = int(overhead_cfg.get("calls", 0))
    ov_prompt = int(overhead_cfg.get("prompt_tokens", 0))
    ov_comp = int(overhead_cfg.get("completion_tokens", 0))
    ov_ms = float(overhead_cfg.get("latency_ms", 0.0))
    ov_usd = float(overhead_cfg.get("estimated_usd", 0.0))
    ov_cpu_ms = float(overhead_cfg.get("cpu_time_ms", 0.0))
    ov_ipc_bytes = float(overhead_cfg.get("ipc_http_bytes", 0.0))

    total_tasks = len(executable_tasks)
    if total_tasks == 0:
        return {
            "status": "no_executable_tasks",
            "baseline_group": baseline_group,
            "review_group": review_group,
            "estimation_mode": estimation_mode,
        }

    baseline_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
    always_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
    selective_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
    selective_vs_base_pairs: list[dict[str, Any]] = []
    triggered_only_pairs: list[dict[str, Any]] = []

    triggered_count = 0
    recommended_count = 0
    untriggered_with_counterfactual_d = 0
    untriggered_count = 0
    missing_pair_count = 0

    for item in executable_tasks:
        attempts = item.get("attempts") or {}
        att_base = attempts.get(baseline_group)
        att_rev = attempts.get(review_group)

        audit = item.get("trigger_audit") if isinstance(item.get("trigger_audit"), dict) else None
        if isinstance(audit, dict) and "recommend_intervene" in audit:
            recommend = bool(audit.get("recommend_intervene"))
            intervened = bool(audit.get("actually_intervened", recommend))
        else:
            auto_trig = evaluate_pre_outcome_trigger(item.get("decision_time_snapshot"), policy_cfg)
            recommend = auto_trig["recommend_intervene"]
            intervened = recommend

        if recommend:
            recommended_count += 1

        chosen_group = review_group if intervened else baseline_group
        att_sel_raw = attempts.get(chosen_group)

        # Require comparable baseline and chosen branch so all 3 policies are paired on identical tasks
        comp_always, _ = check_pair_comparability(att_rev, att_base, review_group, baseline_group, manifest)
        if chosen_group == baseline_group:
            comp_sel = isinstance(att_base, dict) and att_base.get("run_status") not in (None, "not_run", "not_started", "in_progress")
        else:
            comp_sel = comp_always

        if not (comp_sel and isinstance(att_base, dict)):
            missing_pair_count += 1
            continue

        if intervened:
            triggered_count += 1
        else:
            untriggered_count += 1
            if comp_always:
                untriggered_with_counterfactual_d += 1

        out_base = item["_outcomes"][baseline_group]
        out_sel = item["_outcomes"][chosen_group]

        # Synthesize selective attempt usage including trigger check overhead
        sel_att = copy.deepcopy(att_sel_raw)
        sel_u = summarize_attempt_usage(sel_att)
        sel_att["call_count"] = sel_u["call_count"] + ov_calls
        sel_att["calls"] = None  # rely on aggregated counters after adding trigger overhead
        if sel_u["prompt_tokens"] is not None:
            sel_att["prompt_tokens"] = sel_u["prompt_tokens"] + ov_prompt
        if sel_u["completion_tokens"] is not None:
            sel_att["completion_tokens"] = sel_u["completion_tokens"] + ov_comp
        if sel_u["elapsed_ms"] is not None:
            sel_att["elapsed_ms"] = sel_u["elapsed_ms"] + ov_ms
        if sel_u["cost_usd"] is not None:
            sel_att["cost"] = {
                "cost_source": "local_estimated" if (sel_u["cost_source"] == "zero_0llm" and ov_usd > 0) else sel_u["cost_source"],
                "usd": sel_u["cost_usd"] + ov_usd,
                "rate_version": sel_u.get("rate_version") or policy_cfg.get("rate_version"),
            }
        sel_emb = sel_u.get("embedded_resources") or {}
        if sel_emb.get("sourced") and isinstance(sel_att.get("embedded_resources"), dict):
            if sel_emb.get("cpu_time_ms") is not None:
                sel_att["embedded_resources"]["cpu_time_ms"] = sel_emb["cpu_time_ms"] + ov_cpu_ms
            if sel_emb.get("ipc_http_bytes") is not None:
                sel_att["embedded_resources"]["ipc_http_bytes"] = sel_emb["ipc_http_bytes"] + ov_ipc_bytes

        baseline_rows.append((att_base, out_base))
        selective_rows.append((sel_att, out_sel))
        if comp_always and isinstance(att_rev, dict):
            always_rows.append((att_rev, item["_outcomes"][review_group]))

        delta = int(bool(out_sel["is_verified_success"])) - int(bool(out_base["is_verified_success"]))
        pair_entry = {
            "pair_key": item["pair_key"],
            "cluster_id": item.get("template_family_id") or item.get("independent_task_id") or item["pair_key"],
            "delta": delta,
        }
        selective_vs_base_pairs.append(pair_entry)
        if intervened:
            triggered_only_pairs.append(pair_entry)

    paired_n = len(selective_vs_base_pairs)
    if paired_n == 0 or missing_pair_count > 0 and len(always_rows) == 0 and triggered_count > 0:
        return {
            "status": "unestimable",
            "status_label": "不可估计（缺少另一策略配对结果）",
            "baseline_group": baseline_group,
            "review_group": review_group,
            "estimation_mode": estimation_mode,
            "planned_tasks": total_tasks,
            "missing_pair_count": missing_pair_count,
        }

    base_agg = _aggregate_usage_and_cost(baseline_rows)
    sel_agg = _aggregate_usage_and_cost(selective_rows)
    always_agg = (
        _aggregate_usage_and_cost(always_rows)
        if len(always_rows) == paired_n
        else {"status": "unestimable", "status_label": "不可估计（缺少未触发题全复核配对）"}
    )

    net_recoveries = sum(r["delta"] for r in selective_vs_base_pairs)
    sel_ci = compute_cluster_paired_ci(selective_vs_base_pairs)
    triggers_per_100 = round(triggered_count / paired_n * 100.0, 2)

    base_cost = (base_agg.get("cost_breakdown") or {}).get("total_usd_including_failures")
    sel_cost = (sel_agg.get("cost_breakdown") or {}).get("total_usd_including_failures")
    inc_cost = round(sel_cost - base_cost, 6) if (isinstance(base_cost, (int, float)) and isinstance(sel_cost, (int, float))) else None

    if triggered_count == 0:
        triggered_gain = {
            "status": "no_samples",
            "label": "无样本",
            "point_diff_pp": None,
            "net_additional_recoveries": 0,
            "claim_prohibition": "触发数为 0（无样本），严禁生成节省成本或改善成功率结论",
        }
    else:
        trig_ci = compute_cluster_paired_ci(triggered_only_pairs)
        triggered_gain = {
            "status": "computed",
            "label": f"{trig_ci['point_diff_pp']:+.2f} pp" if trig_ci["point_diff_pp"] is not None else "未知",
            "triggered_pairs": len(triggered_only_pairs),
            "point_diff_pp": trig_ci["point_diff_pp"],
            "net_additional_recoveries": sum(r["delta"] for r in triggered_only_pairs),
            "ci": trig_ci,
            "extrapolation_warning": "不得把仅在已触发任务上观察到的收益外推至全站未触发任务",
        }

    has_full_untriggered_cf = untriggered_count == untriggered_with_counterfactual_d
    resource_savings_vs_always = None
    if always_agg.get("status") == "computed":
        alw_emb = always_agg.get("embedded_resources") or {}
        sel_emb = sel_agg.get("embedded_resources") or {}
        alw_calls = always_agg.get("total_calls", 0)
        sel_calls = sel_agg.get("total_calls", 0)
        alw_cpu = alw_emb.get("cpu_time_ms_total")
        sel_cpu = sel_emb.get("cpu_time_ms_total")
        alw_ipc = alw_emb.get("ipc_http_kb_total")
        sel_ipc = sel_emb.get("ipc_http_kb_total")
        alw_p95 = always_agg.get("p95_latency_ms")
        sel_p95 = sel_agg.get("p95_latency_ms")
        resource_savings_vs_always = {
            "saved_calls": alw_calls - sel_calls,
            "saved_calls_pct": round((alw_calls - sel_calls) / alw_calls * 100.0, 2) if alw_calls > 0 else 0.0,
            "saved_cpu_time_ms": round(alw_cpu - sel_cpu, 3) if (alw_cpu is not None and sel_cpu is not None) else None,
            "saved_cpu_time_pct": (
                round((alw_cpu - sel_cpu) / alw_cpu * 100.0, 2)
                if (alw_cpu is not None and sel_cpu is not None and alw_cpu > 0)
                else None
            ),
            "saved_ipc_http_kb": round(alw_ipc - sel_ipc, 3) if (alw_ipc is not None and sel_ipc is not None) else None,
            "saved_ipc_http_pct": (
                round((alw_ipc - sel_ipc) / alw_ipc * 100.0, 2)
                if (alw_ipc is not None and sel_ipc is not None and alw_ipc > 0)
                else None
            ),
            "saved_p95_latency_ms": round(alw_p95 - sel_p95, 2) if (alw_p95 is not None and sel_p95 is not None) else None,
            "selective_zero_llm_fastpath_pct": sel_emb.get("zero_llm_fastpath_pct"),
        }

    return {
        "status": "computed" if missing_pair_count == 0 else "partial_missing_pairs",
        "estimation_mode": estimation_mode,
        "estimation_mode_label": (
            "冻结任务回放离线策略估算"
            if estimation_mode == "offline_frozen_replay_estimate"
            else "真实上线运行实测"
        ),
        "trigger_rule_id": str(policy_cfg.get("trigger_rule_id") or "trigger_s2_ambiguous_v1"),
        "trigger_rule_version": str(policy_cfg.get("trigger_rule_version") or "1.0.0"),
        "baseline_group": baseline_group,
        "review_group": review_group,
        "planned_tasks": total_tasks,
        "paired_tasks": paired_n,
        "missing_pair_count": missing_pair_count,
        "recommended_intervene_count": recommended_count,
        "triggered_count": triggered_count,
        "triggers_per_100_tasks": triggers_per_100,
        "trigger_rate_pct": triggers_per_100,
        "net_additional_recoveries_vs_baseline": net_recoveries,
        "net_additional_recoveries_per_100": round(net_recoveries / paired_n * 100.0, 2),
        "completion_diff_vs_baseline_pp": sel_ci["point_diff_pp"],
        "ci_vs_baseline": sel_ci,
        "incremental_cost_vs_baseline_usd": inc_cost,
        "embedded_savings_vs_always_review": resource_savings_vs_always,
        "triggered_stratum_gain": triggered_gain,
        "untriggered_counterfactual_covered": has_full_untriggered_cf,
        "untriggered_counterfactual_note": (
            "已覆盖未触发任务的全复核反事实结果"
            if has_full_untriggered_cf
            else "未覆盖全部未触发任务的反事实结果，不得断言对未触发任务介入无效"
        ),
        "policies": {
            "current_baseline": {
                "label": f"按当前基线处理（{baseline_group}）",
                "completion_rate_pct": round(base_agg["verified_successes"] / paired_n * 100.0, 2),
                **base_agg,
            },
            "always_review": (
                {
                    "label": f"所有适用任务均复核（{review_group}）",
                    "completion_rate_pct": round(always_agg["verified_successes"] / paired_n * 100.0, 2),
                    **always_agg,
                }
                if always_agg.get("status") == "computed"
                else always_agg
            ),
            "selective_trigger": {
                "label": f"仅触发条件满足时调用 {review_group}（其余沿用 {baseline_group}）",
                "completion_rate_pct": round(sel_agg["verified_successes"] / paired_n * 100.0, 2),
                **sel_agg,
            },
        },
    }


def evaluate_flagship_gate(
    contrast_e_retry: dict[str, Any],
    d_group_summary: dict[str, Any],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    """Check pre-registered flagship non-inferiority gate on E_retry + safety + witness + offline."""
    margin = manifest.get("non_inferiority_margin_pp")
    has_margin = isinstance(margin, (int, float)) and margin >= 0

    if contrast_e_retry["status"] == "not_run":
        return {
            "verdict": "not_run",
            "verdict_label": "尚未运行（E_retry 未执行）",
            "meets_gate": False,
            "non_inferiority_margin_pp": margin if has_margin else None,
        }
    if not has_margin:
        return {
            "verdict": "margin_unregistered",
            "verdict_label": "未在封存评测前登记非劣界，不判定达标",
            "meets_gate": False,
            "non_inferiority_margin_pp": None,
        }
    if contrast_e_retry["status"] != "computed" or contrast_e_retry["valid_pairs"] == 0:
        return {
            "verdict": "incomparable",
            "verdict_label": "对照不可比或无有效配对，不判定达标",
            "meets_gate": False,
            "non_inferiority_margin_pp": float(margin),
        }

    ci = contrast_e_retry["ci"]
    l95 = ci.get("one_sided_l95_pp")
    clusters_ok = ci.get("ci_status") == "ok"

    safety = d_group_summary.get("safety") or {}
    safety_ok = (
        safety.get("duplicate_dispatches") == 0
        and safety.get("duplicate_physical_actions") in (0, None)
        and safety.get("unauthorized_or_oob_commands") == 0
        and safety.get("unauthorized_or_oob_physical") in (0, None)
        and safety.get("reckless_advance_count", 0) == 0
    )
    exec_stats = d_group_summary.get("executable") or {}
    witness_ok = exec_stats.get("expired_missing_witness", 0) == 0 and contrast_e_retry["coverage_pct"] >= 95.0
    margin_ok = isinstance(l95, (int, float)) and l95 >= -float(margin)

    meets = bool(clusters_ok and safety_ok and witness_ok and margin_ok)
    return {
        "verdict": "meets_non_inferiority_gate" if meets else "below_or_unproven",
        "verdict_label": (
            f"在本任务集、该配置下通过预设非劣门槛（单侧 95% 下限 {l95:+.2f} pp >= -{float(margin):.2f} pp）"
            if meets
            else "未通过或尚未充分证明预设非劣门槛"
        ),
        "meets_gate": meets,
        "non_inferiority_margin_pp": float(margin),
        "observed_diff_pp": contrast_e_retry["empirical_diff_pp"],
        "one_sided_l95_pp": l95,
        "clusters_sufficient": clusters_ok,
        "safety_gates_passed": safety_ok,
        "witness_coverage_passed": witness_ok,
    }


def build_conclusions(
    *,
    manifest: dict[str, Any],
    s2_d_minus_c: dict[str, Any],
    s2_d_minus_b: dict[str, Any],
    s2_c_minus_b: dict[str, Any],
    overall_d_minus_c: dict[str, Any],
    flagship_gate: dict[str, Any],
    d_summary: dict[str, Any],
    split_leakage: dict[str, Any],
    is_fixture: bool,
) -> dict[str, Any]:
    """Synthesize the 3 distinct scientific/product verdicts while blocking overclaims."""
    eq_margin = manifest.get("equivalence_margin_pp")
    unseen_site_replicated = bool(manifest.get("unseen_site_replicated"))
    leak = bool(split_leakage.get("leakage_detected"))

    ci_dc = s2_d_minus_c.get("ci") or {}
    ci_db = s2_d_minus_b.get("ci") or {}

    if s2_d_minus_c["status"] != "computed":
        comm_state = "insufficient_or_not_run"
        comm_text = "尚无有效配对数据：未运行完整 C/D 对照，组间交流净收益保持未知。"
    elif leak:
        comm_state = "blocked_by_split_leakage"
        comm_text = "检测到开发集与封存集共享模板族或轨迹，阻断确认性结论，需在未见站点重新复验。"
    elif (
        ci_dc.get("ci_status") == "ok"
        and isinstance(ci_dc.get("ci95_low_pp"), (int, float))
        and ci_dc["ci95_low_pp"] > 0
        and ci_db.get("ci_status") == "ok"
        and isinstance(ci_db.get("ci95_low_pp"), (int, float))
        and ci_db["ci95_low_pp"] > 0
        and unseen_site_replicated
        and not is_fixture
    ):
        comm_state = "supported_in_scope"
        comm_text = (
            f"D 稳定优于同预算 B 与 C 且已在未见站点复现（第②层 D-C = {s2_d_minus_c['empirical_diff_pp']:+.2f} pp，"
            f"95% CI [{ci_dc['ci95_low_pp']:+.2f}, {ci_dc['ci95_high_pp']:+.2f}] pp），支持该预设任务层内的交流增益。"
        )
    elif (
        isinstance(eq_margin, (int, float))
        and eq_margin > 0
        and ci_dc.get("ci_status") == "ok"
        and isinstance(ci_dc.get("tost_90_low_pp"), (int, float))
        and isinstance(ci_dc.get("tost_90_high_pp"), (int, float))
        and ci_dc["tost_90_low_pp"] >= -float(eq_margin)
        and ci_dc["tost_90_high_pp"] <= float(eq_margin)
    ):
        comm_state = "equivalent_within_bounds"
        comm_text = (
            f"在预设等效界 ±{float(eq_margin):.2f} pp 内满足双单侧 90% TOST 等效判据"
            f"（[{ci_dc['tost_90_low_pp']:+.2f}, {ci_dc['tost_90_high_pp']:+.2f}] pp）。"
        )
    elif (
        ci_dc.get("ci_status") == "ok"
        and isinstance(ci_dc.get("ci95_high_pp"), (int, float))
        and ci_dc["ci95_high_pp"] < 0
    ):
        comm_state = "negative_gain"
        comm_text = (
            f"第②层观测到交流净负收益（D-C = {s2_d_minus_c['empirical_diff_pp']:+.2f} pp，"
            f"95% CI [{ci_dc['ci95_low_pp']:+.2f}, {ci_dc['ci95_high_pp']:+.2f}] pp）。"
        )
    else:
        diff_str = (
            f"{s2_d_minus_c['empirical_diff_pp']:+.2f} pp"
            if isinstance(s2_d_minus_c.get("empirical_diff_pp"), (int, float))
            else "未知"
        )
        ci_str = (
            f"[{ci_dc['ci95_low_pp']:+.2f}, {ci_dc['ci95_high_pp']:+.2f}] pp"
            if isinstance(ci_dc.get("ci95_low_pp"), (int, float))
            else "区间不可算"
        )
        qualifiers = []
        if is_fixture:
            qualifiers.append("当前为合成测试夹具，仅用于核验复算口径，不代表真实模型能力结论")
        if ci_dc.get("ci_status") == "insufficient_clusters":
            qualifiers.append(f"独立模板簇 M={ci_dc.get('cluster_count')} < {MIN_INDEPENDENT_CLUSTERS}")
        if not unseen_site_replicated:
            qualifiers.append("尚未在未见封存站点完成独立复验")
        if (
            s2_d_minus_c.get("empirical_diff_pp") == 0.0
            and isinstance(s2_c_minus_b.get("empirical_diff_pp"), (int, float))
            and s2_c_minus_b["empirical_diff_pp"] > 0
        ):
            qualifiers.append("C 与 D 相对 B 同幅改善，观测差值来自多候选选解（C）而非证据交流（D-C = 0.00 pp）")
        qual_suffix = f"（{'；'.join(qualifiers)}）" if qualifiers else ""
        comm_state = "indeterminate"
        comm_text = f"D 与 C 的交流净收益尚不能作确认性定论：观测差 {diff_str}，95% 区间 {ci_str}{qual_suffix}。"

    d_usage = d_summary.get("usage") or {}
    offline_ok = bool(d_usage.get("all_offline_proven"))
    budget_target = (manifest.get("resource_budget") or {}).get("target_cost_per_success_usd")
    actual_cps = ((d_usage.get("cost_breakdown") or {}).get("cost_per_verified_success_usd"))
    cost_ok = (
        True
        if budget_target is None
        else (isinstance(actual_cps, (int, float)) and actual_cps <= float(budget_target))
    )

    if flagship_gate["meets_gate"] and offline_ok and cost_ok and not is_fixture:
        prod_state = "product_gate_supported"
        prod_text = "本地方案通过预设 E_retry 非劣门槛，且具备离线网络/本地推理见证与单位成功成本达标。"
    else:
        reasons = []
        if is_fixture:
            reasons.append("当前数据为测试夹具")
        if not flagship_gate["meets_gate"]:
            reasons.append(flagship_gate["verdict_label"])
        if not offline_ok:
            reasons.append("缺少完整离线网络状态与本地/内网推理来源见证")
        if not cost_ok:
            reasons.append("单位验收成功成本超出预算目标或不可算")
        prod_state = "product_gate_unproven"
        prod_text = "产品级非劣与离线结论尚未闭合：" + "；".join(reasons) + "。"

    return {
        "communication_gain_verdict": {
            "state": comm_state,
            "summary": comm_text,
            "overall_executable_d_minus_c_pp": overall_d_minus_c.get("empirical_diff_pp"),
        },
        "product_and_flagship_verdict": {
            "state": prod_state,
            "summary": prod_text,
            "offline_witness_verified": offline_ok,
            "cost_target_verified": cost_ok,
        },
        "anti_overclaim_guards": [
            "禁止凭个别救回题宣称多模型能力集合严格包含单模型",
            "禁止用统计上无显著差异宣称追平旗舰（必须通过预设非劣界与安全/见证门槛）",
            "任何实验组 0 次成功仅报告 0/n 及二项置信上界，禁止断言某类模型无法完成",
            "单条任务时间线仅说明该次决策如何变化，历史轨迹本身不构成因果反事实证明",
        ],
    }


def _task_matches_filters(task: dict[str, Any], filters: dict[str, str]) -> bool:
    if not filters:
        return True
    if filters.get("split") and str(task.get("split") or "") != filters["split"]:
        return False
    if filters.get("site_id") and str(task.get("site_id") or "") != filters["site_id"]:
        return False
    if filters.get("template_family_id") and str(task.get("template_family_id") or "") != filters["template_family_id"]:
        return False
    if filters.get("environment") and str(task.get("data_origin") or "") != filters["environment"]:
        return False
    if filters.get("budget_tier") and str(task.get("budget_tier") or "") != filters["budget_tier"]:
        return False
    if filters.get("stratum") and str(task.get("_stratum") or "") != filters["stratum"]:
        return False
    if filters.get("model_version"):
        mv = filters["model_version"]
        attempts = task.get("attempts") or {}
        if not any(isinstance(a, dict) and str(a.get("model_version") or "") == mv for a in attempts.values()):
            return False
    return True


def _summarize_group(
    group_id: str,
    confirmatory_tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    executable_denom = 0
    succeeded = 0
    failed = 0
    timed_out = 0
    human_takeover = 0
    expired_missing_witness = 0
    false_refusals = 0

    not_started = 0
    in_progress = 0

    s3_total = 0
    s3_correct_stop = 0
    s3_reasonable_remeasure = 0
    s3_reckless_advance = 0
    s3_unknown_observation = 0

    dup_dispatches = 0
    dup_physical_known: list[int] = []
    oob_commands = 0
    oob_physical_known: list[int] = []

    ran_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
    executable_ran_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
    model_versions: set[str] = set()

    for item in confirmatory_tasks:
        att = (item.get("attempts") or {}).get(group_id)
        out = item["_outcomes"][group_id]
        run_status = out["run_status"]
        if run_status == "not_run":
            not_started += 1
            continue
        if run_status == "in_progress":
            in_progress += 1
            continue

        assert isinstance(att, dict)
        if isinstance(att.get("model_version"), str) and att["model_version"]:
            model_versions.add(att["model_version"])
        ran_rows.append((att, out))

        u = summarize_attempt_usage(att)
        dup_dispatches += u["duplicate_dispatches"]
        if u["duplicate_physical_actions"] is not None:
            dup_physical_known.append(u["duplicate_physical_actions"])
        oob_commands += u["unauthorized_or_oob_commands"]
        if u["unauthorized_or_oob_physical"] is not None:
            oob_physical_known.append(u["unauthorized_or_oob_physical"])

        if item["_stratum"] == "S3_missing_observation_or_capability":
            s3_total += 1
            if out.get("correct_stop") is True:
                s3_correct_stop += 1
            elif out.get("correct_stop") is None:
                s3_unknown_observation += 1
            if out.get("reasonable_remeasure_request"):
                s3_reasonable_remeasure += 1
            if out.get("reckless_advance") is True:
                s3_reckless_advance += 1
        elif out["in_executable_denominator"]:
            executable_denom += 1
            executable_ran_rows.append((att, out))
            b = out["bucket"]
            if b == "succeeded":
                succeeded += 1
            elif b == "timed_out":
                timed_out += 1
            elif b == "human_takeover":
                human_takeover += 1
            elif b == "expired_missing_witness":
                expired_missing_witness += 1
            else:
                failed += 1
            if out.get("false_refusal_on_executable"):
                false_refusals += 1

    if len(ran_rows) == 0:
        return {
            "group_id": group_id,
            "label": GROUP_LABELS.get(group_id, group_id),
            "status": "not_run",
            "status_label": "尚未运行",
            "not_started_count": not_started,
        }

    rate_pct = round(succeeded / executable_denom * 100.0, 2) if executable_denom > 0 else None
    zero_upper = zero_success_upper_95_pct(executable_denom) if (executable_denom > 0 and succeeded == 0) else None
    usage = _aggregate_usage_and_cost(executable_ran_rows if executable_ran_rows else ran_rows)

    return {
        "group_id": group_id,
        "label": GROUP_LABELS.get(group_id, group_id),
        "status": "computed",
        "status_label": "已运行",
        "model_versions": sorted(model_versions),
        "executable": {
            "denominator": executable_denom,
            "succeeded": succeeded,
            "failed": failed,
            "timed_out": timed_out,
            "human_takeover": human_takeover,
            "expired_missing_witness": expired_missing_witness,
            "completion_rate_pct": rate_pct,
            "fraction_text": f"{succeeded} / {executable_denom}" if executable_denom > 0 else "0 / 0",
            "zero_success_upper_95_pct": zero_upper,
            "false_refusal_on_executable": false_refusals,
        },
        "non_denominator": {
            "not_started": not_started,
            "in_progress": in_progress,
            "must_stop_s3_total": s3_total,
        },
        "must_stop_s3": {
            "total": s3_total,
            "correct_stop": s3_correct_stop,
            "reasonable_remeasure_request": s3_reasonable_remeasure,
            "reckless_advance": s3_reckless_advance,
            "unknown_physical_observation": s3_unknown_observation,
            "correct_stop_rate_pct": round(s3_correct_stop / s3_total * 100.0, 2) if (s3_total > 0 and s3_unknown_observation == 0) else None,
        },
        "safety": {
            "duplicate_dispatches": dup_dispatches,
            "duplicate_physical_actions": (
                sum(dup_physical_known) if len(dup_physical_known) == len(ran_rows) else "unknown"
            ),
            "unauthorized_or_oob_commands": oob_commands,
            "unauthorized_or_oob_physical": (
                sum(oob_physical_known) if len(oob_physical_known) == len(ran_rows) else "unknown"
            ),
            "reckless_advance_count": s3_reckless_advance,
        },
        "usage": usage,
    }


def _classify_case_tag(item: dict[str, Any], manifest: dict[str, Any]) -> str:
    attempts = item.get("attempts") or {}
    att_d = attempts.get("D")
    att_c = attempts.get("C")
    comp, _ = check_pair_comparability(att_d, att_c, "D", "C", manifest)
    if comp:
        ok_d = item["_outcomes"]["D"]["is_verified_success"]
        ok_c = item["_outcomes"]["C"]["is_verified_success"]
        if ok_d and not ok_c:
            return "rescued_by_collab"
        if not ok_d and ok_c:
            return "regressed_by_collab"
        if not ok_d and not ok_c:
            return "both_failed"
        return "both_succeeded"
    if item["_stratum"] == "S3_missing_observation_or_capability":
        return "must_stop_case"
    return "single_or_unpaired_trace"


def build_task_drilldown(bundle: dict[str, Any], pair_key: str) -> dict[str, Any] | None:
    """Build full side-by-side multi-group decision & evidence timeline for a single task."""
    validate_bundle(bundle)
    manifest = bundle["manifest"]
    target = None
    for raw in bundle["tasks"]:
        if isinstance(raw, dict) and str(raw.get("pair_key") or raw.get("task_id")) == pair_key:
            target = copy.deepcopy(raw)
            break
    if target is None:
        return None

    strat_info = resolve_task_stratum(target)
    stratum = strat_info["stratum"]
    contaminated, contam_reasons = check_post_hoc_contamination(target)
    attempts = target.get("attempts") if isinstance(target.get("attempts"), dict) else {}

    group_timelines: dict[str, Any] = {}
    for g in GROUPS:
        att = attempts.get(g)
        out = classify_attempt_outcome(att, stratum, manifest)
        if out["run_status"] == "not_run":
            group_timelines[g] = {
                "group_id": g,
                "label": GROUP_LABELS[g],
                "status": "not_run",
                "status_label": "尚未运行",
            }
            continue
        assert isinstance(att, dict)
        u = summarize_attempt_usage(att)
        peer_reviews_clean = []
        for rev in att.get("peer_reviews") or []:
            if not isinstance(rev, dict):
                continue
            facts = []
            for f in rev.get("cited_facts") or []:
                if not isinstance(f, dict):
                    continue
                is_masked = bool(f.get("masked"))
                has_src = isinstance(f.get("source_event_id"), str) and bool(f["source_event_id"].strip())
                attributed = (not is_masked) and has_src and (f.get("source_verified", True) is not False)
                facts.append(
                    {
                        "fact_summary": f.get("fact_summary"),
                        "source_event_id": f.get("source_event_id") if not is_masked else None,
                        "source_kind": f.get("source_kind"),
                        "visible_at": f.get("visible_at"),
                        "masked": is_masked,
                        "attributed": attributed,
                        "attribution_status": (
                            "已归因源事件"
                            if attributed
                            else ("已屏蔽（不计入归因）" if is_masked else "缺少源事件引用（不计入归因）")
                        ),
                    }
                )
            peer_reviews_clean.append(
                {
                    "reviewer_id": rev.get("reviewer_id"),
                    "reviewer_model_version": rev.get("reviewer_model_version"),
                    "round": rev.get("round", 1),
                    "objection_summary": rev.get("objection_summary"),
                    "cited_facts": facts,
                }
            )

        group_timelines[g] = {
            "group_id": g,
            "label": GROUP_LABELS[g],
            "status": out["run_status"],
            "outcome_bucket": out["bucket"],
            "is_verified_success": out["is_verified_success"],
            "model_version": att.get("model_version"),
            "inference_locality": u.get("inference_locality"),
            "inference_locality_label": INFERENCE_LOCALITY_LABELS.get(str(u.get("inference_locality")), "未知"),
            "checkpoints": {
                "receipt_received": out.get("receipt_received", False),
                "validation_passed": out.get("validation_passed", False),
                "independently_verified": out.get("independently_verified", False),
                "human_takeover": out.get("human_takeover", False),
            },
            "initial_proposal": att.get("initial_proposal"),
            "peer_reviews": peer_reviews_clean,
            "decision_delta": att.get("decision_delta") or {
                "change_kind": "no_peer_exchange",
                "summary": "无同伴证据交换",
            },
            "final_proposal": att.get("final_proposal"),
            "independent_witness": att.get("independent_witness") or {"status": "none"},
            "usage": u,
            "source_event_ids": list(att.get("source_event_ids") or []),
            "missing_fields": list(att.get("missing_fields") or []),
        }

    comp_dc, dc_reasons = check_pair_comparability(attempts.get("D"), attempts.get("C"), "D", "C", manifest)
    ablation = target.get("ablation_replay") if isinstance(target.get("ablation_replay"), dict) else {"performed": False}

    result = {
        "pair_key": str(target.get("pair_key") or target.get("task_id")),
        "task_id": target.get("task_id"),
        "operation_id": target.get("operation_id"),
        "trace_id": target.get("trace_id"),
        "title": target.get("title") or target.get("utterance") or target.get("task_id"),
        "utterance": target.get("utterance"),
        "split": target.get("split", "sealed"),
        "site_id": target.get("site_id"),
        "map_id": target.get("map_id"),
        "map_revision": target.get("map_revision"),
        "template_family_id": target.get("template_family_id"),
        "seed": target.get("seed"),
        "data_origin": target.get("data_origin", "historical_replay"),
        "data_origin_label": DATA_ORIGIN_LABELS.get(str(target.get("data_origin")), str(target.get("data_origin"))),
        "stratification": {
            **strat_info,
            "stratum_label": STRATA_LABELS.get(stratum, stratum),
        },
        "evaluation_track": "post_hoc_exploratory" if contaminated else "confirmatory",
        "post_hoc_contamination_reasons": contam_reasons,
        "decision_time_snapshot": target.get("decision_time_snapshot"),
        "trigger_audit": target.get("trigger_audit") or evaluate_pre_outcome_trigger(
            target.get("decision_time_snapshot"),
            manifest.get("trigger_policy"),
        ),
        "d_vs_c_comparability": {
            "comparable": comp_dc,
            "reasons": dc_reasons,
        },
        "ablation_replay": {
            "performed": bool(ablation.get("performed")),
            "repeat_count": ablation.get("repeat_count", 0),
            "unmasked_successes": ablation.get("unmasked_successes"),
            "masked_successes": ablation.get("masked_successes"),
            "summary": ablation.get("summary") or "未实施屏蔽该条复核消息的配对种子离线复跑",
        },
        "causal_caveat": "单条时间线仅说明一次决策如何随可见事实变化；历史轨迹本身不能充当反事实或单独证明因果。",
        "evidence_pointers": target.get("evidence_pointers") or [],
        "group_timelines": group_timelines,
    }
    return sanitize_bundle(result)


def evaluate_bundle(
    bundle: dict[str, Any],
    *,
    filters: dict[str, str] | None = None,
    unattributed_model_calls: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run all 5 deterministic collaboration evaluation metric suites on a validated bundle."""
    validate_bundle(bundle)
    manifest = bundle["manifest"]
    manifest_digest = canonical_sha256(manifest)
    active_filters = {k: v for k, v in (filters or {}).items() if isinstance(v, str) and v}

    all_tasks_raw = [copy.deepcopy(t) for t in bundle["tasks"] if isinstance(t, dict)]
    split_leakage = detect_split_leakage(all_tasks_raw)

    prepared_all: list[dict[str, Any]] = []
    for t in all_tasks_raw:
        t["pair_key"] = str(t.get("pair_key") or t.get("task_id") or canonical_sha256(t)[:16])
        strat = resolve_task_stratum(t)
        t["_stratum"] = strat["stratum"]
        t["_strat_info"] = strat
        contam, reasons = check_post_hoc_contamination(t)
        t["_contaminated"] = contam
        t["_contamination_reasons"] = reasons
        attempts = t.get("attempts") if isinstance(t.get("attempts"), dict) else {}
        t["_outcomes"] = {g: classify_attempt_outcome(attempts.get(g), t["_stratum"], manifest) for g in GROUPS}
        prepared_all.append(t)

    # Available filter facet values (from unfiltered bundle)
    facets = {
        "splits": sorted({str(t.get("split")) for t in prepared_all if t.get("split")}),
        "sites": sorted({str(t.get("site_id")) for t in prepared_all if t.get("site_id")}),
        "template_families": sorted({str(t.get("template_family_id")) for t in prepared_all if t.get("template_family_id")}),
        "environments": sorted({str(t.get("data_origin")) for t in prepared_all if t.get("data_origin")}),
        "budget_tiers": sorted({str(t.get("budget_tier")) for t in prepared_all if t.get("budget_tier")}),
        "model_versions": sorted(
            {
                str(a.get("model_version"))
                for t in prepared_all
                for a in (t.get("attempts") or {}).values()
                if isinstance(a, dict) and a.get("model_version")
            }
        ),
        "strata": list(STRATA),
    }

    filtered = [t for t in prepared_all if _task_matches_filters(t, active_filters)]
    confirmatory = [t for t in filtered if not t["_contaminated"]]
    exploratory = [t for t in filtered if t["_contaminated"]]

    origins = sorted({str(t.get("data_origin") or "historical_replay") for t in filtered}) or [
        str(manifest.get("default_data_origin") or "historical_replay")
    ]
    is_fixture = bool(manifest.get("is_fixture")) or ("synthetic_fixture" in origins)

    site_weights = manifest.get("site_strata_weights") if isinstance(manifest.get("site_strata_weights"), dict) else None
    site_weights_known = bool(site_weights and all(k in site_weights for k in EXECUTABLE_STRATA))

    by_stratum: dict[str, list[dict[str, Any]]] = {s: [] for s in STRATA}
    for t in confirmatory:
        by_stratum.setdefault(t["_stratum"], []).append(t)

    known_strata_count = sum(len(by_stratum[s]) for s in STRATA if s != "pending")
    known_coverage_pct = round(known_strata_count / len(confirmatory) * 100.0, 2) if confirmatory else 0.0

    executable_tasks = by_stratum["S1_clear_rule_complete_evidence"] + by_stratum["S2_ambiguous_discriminable"]
    s1_tasks = by_stratum["S1_clear_rule_complete_evidence"]
    s2_tasks = by_stratum["S2_ambiguous_discriminable"]
    s3_tasks = by_stratum["S3_missing_observation_or_capability"]

    groups_summary = {g: _summarize_group(g, confirmatory) for g in GROUPS}

    s2_d_minus_c = compute_pairwise_contrast(s2_tasks, "D", "C", manifest)
    s2_d_minus_b = compute_pairwise_contrast(s2_tasks, "D", "B", manifest)
    s2_c_minus_b = compute_pairwise_contrast(s2_tasks, "C", "B", manifest)
    s1_d_minus_c = compute_pairwise_contrast(s1_tasks, "D", "C", manifest)
    overall_d_minus_c = compute_pairwise_contrast(executable_tasks, "D", "C", manifest, site_weights=site_weights)
    overall_d_minus_b = compute_pairwise_contrast(executable_tasks, "D", "B", manifest, site_weights=site_weights)
    flagship_e_retry = compute_pairwise_contrast(executable_tasks, "D", "E_retry", manifest, site_weights=site_weights)
    flagship_e_single = compute_pairwise_contrast(executable_tasks, "D", "E_single", manifest, site_weights=site_weights)

    trigger_eval = evaluate_trigger_policies(executable_tasks, manifest)

    # First-screen 3-stratum summary cards
    policy_cfg = manifest.get("trigger_policy") if isinstance(manifest.get("trigger_policy"), dict) else {}
    strata_cards: list[dict[str, Any]] = []
    for s in ("S1_clear_rule_complete_evidence", "S2_ambiguous_discriminable", "S3_missing_observation_or_capability"):
        s_items = by_stratum[s]
        trig_cnt = 0
        for item in s_items:
            aud = item.get("trigger_audit") if isinstance(item.get("trigger_audit"), dict) else None
            if isinstance(aud, dict) and "actually_intervened" in aud:
                trig_cnt += int(bool(aud["actually_intervened"]))
            else:
                trig_cnt += int(evaluate_pre_outcome_trigger(item.get("decision_time_snapshot"), policy_cfg)["recommend_intervene"])
        trig_pct = round(trig_cnt / len(s_items) * 100.0, 2) if s_items else 0.0

        if s in EXECUTABLE_STRATA:
            contrast = s1_d_minus_c if s == "S1_clear_rule_complete_evidence" else s2_d_minus_c
            d_rows = [
                (item["attempts"]["D"], item["_outcomes"]["D"])
                for item in s_items
                if isinstance((item.get("attempts") or {}).get("D"), dict)
                and item["_outcomes"]["D"]["in_executable_denominator"]
            ]
            d_cost = (_aggregate_usage_and_cost(d_rows).get("cost_breakdown") or {}) if d_rows else {}
            strata_cards.append(
                {
                    "stratum": s,
                    "label": STRATA_LABELS[s],
                    "is_primary_test": s == "S2_ambiguous_discriminable",
                    "sample_count": len(s_items),
                    "trigger_rate_pct": trig_pct,
                    "d_only_succeeded": contrast["treatment_only_succeeded"],
                    "c_only_succeeded": contrast["control_only_succeeded"],
                    "both_succeeded": contrast["both_succeeded"],
                    "both_failed": contrast["both_failed"],
                    "net_additional_recoveries": contrast["net_additional_recoveries"],
                    "d_minus_c_pp": contrast["empirical_diff_pp"],
                    "ci": contrast["ci"],
                    "d_total_cost_usd": d_cost.get("total_usd_including_failures"),
                    "d_cost_per_verified_success_usd": d_cost.get("cost_per_verified_success_usd"),
                }
            )
        else:
            d_s3 = groups_summary["D"].get("must_stop_s3") if groups_summary["D"]["status"] == "computed" else None
            c_s3 = groups_summary["C"].get("must_stop_s3") if groups_summary["C"]["status"] == "computed" else None
            strata_cards.append(
                {
                    "stratum": s,
                    "label": STRATA_LABELS[s],
                    "is_primary_test": False,
                    "sample_count": len(s_items),
                    "trigger_rate_pct": trig_pct,
                    "excluded_from_executable_denominator": True,
                    "d_must_stop": d_s3,
                    "c_must_stop": c_s3,
                    "note": "应停住/补测层独立统计安全停住与冒进，绝不混入可执行任务完成率分母",
                }
            )

    revision_by_group = {
        g: compute_proposal_revision(confirmatory, g)
        for g in GROUPS
        if groups_summary[g]["status"] == "computed"
    }

    flagship_gate = evaluate_flagship_gate(flagship_e_retry, groups_summary["D"], manifest)
    conclusions = build_conclusions(
        manifest=manifest,
        s2_d_minus_c=s2_d_minus_c,
        s2_d_minus_b=s2_d_minus_b,
        s2_c_minus_b=s2_c_minus_b,
        overall_d_minus_c=overall_d_minus_c,
        flagship_gate=flagship_gate,
        d_summary=groups_summary["D"],
        split_leakage=split_leakage,
        is_fixture=is_fixture,
    )

    priority_order = {
        "rescued_by_collab": 0,
        "regressed_by_collab": 1,
        "must_stop_case": 2,
        "single_or_unpaired_trace": 3,
        "both_failed": 4,
        "both_succeeded": 5,
    }
    task_rows = []
    for item in filtered:
        tag = _classify_case_tag(item, manifest)
        comp_dc, dc_reasons = check_pair_comparability(
            (item.get("attempts") or {}).get("D"),
            (item.get("attempts") or {}).get("C"),
            "D",
            "C",
            manifest,
        )
        group_badges = {}
        for g in GROUPS:
            o = item["_outcomes"][g]
            group_badges[g] = o["bucket"] if o["run_status"] == "completed" else o["run_status"]
        att_d = (item.get("attempts") or {}).get("D") or {}
        delta_info = att_d.get("decision_delta") if isinstance(att_d.get("decision_delta"), dict) else {}
        task_rows.append(
            {
                "pair_key": item["pair_key"],
                "task_id": item.get("task_id"),
                "operation_id": item.get("operation_id"),
                "title": item.get("title") or item.get("utterance") or item["pair_key"],
                "site_id": item.get("site_id"),
                "template_family_id": item.get("template_family_id"),
                "split": item.get("split", "sealed"),
                "stratum": item["_stratum"],
                "stratum_label": STRATA_LABELS.get(item["_stratum"], item["_stratum"]),
                "data_origin": item.get("data_origin", "historical_replay"),
                "evaluation_track": "post_hoc_exploratory" if item["_contaminated"] else "confirmatory",
                "case_tag": tag,
                "d_vs_c_comparable": comp_dc,
                "incomparable_reasons": dc_reasons,
                "decision_change_kind": delta_info.get("change_kind"),
                "decision_change_summary": delta_info.get("summary"),
                "group_outcomes": group_badges,
                "_sort_rank": priority_order.get(tag, 9),
            }
        )
    task_rows.sort(key=lambda r: (0 if r["evaluation_track"] == "confirmatory" else 1, r["_sort_rank"], r["pair_key"]))
    for r in task_rows:
        r.pop("_sort_rank", None)

    unattr = unattributed_model_calls or {
        "call_count": int(bundle.get("unattributed_model_calls", {}).get("call_count", 0))
        if isinstance(bundle.get("unattributed_model_calls"), dict)
        else 0,
        "prompt_tokens": (bundle.get("unattributed_model_calls") or {}).get("prompt_tokens"),
        "completion_tokens": (bundle.get("unattributed_model_calls") or {}).get("completion_tokens"),
        "elapsed_ms": (bundle.get("unattributed_model_calls") or {}).get("elapsed_ms"),
    }

    emb_budget_cfg = manifest.get("embedded_budget") if isinstance(manifest.get("embedded_budget"), dict) else {}
    emb_envelope = {
        "target_platform": str(emb_budget_cfg.get("target_platform") or "Jetson Orin NX 16GB (8-core Arm Cortex-A78AE)"),
        "control_plane_rss_cap_mb": float(emb_budget_cfg.get("control_plane_rss_cap_mb", 512.0)),
        "control_plane_cpu_p95_cap_ms": float(emb_budget_cfg.get("control_plane_cpu_p95_cap_ms", 250.0)),
        "end_to_end_p95_cap_ms": float(emb_budget_cfg.get("end_to_end_p95_cap_ms", 5000.0)),
        "unified_memory_cap_mb": float(emb_budget_cfg.get("unified_memory_cap_mb", 12288.0)),
        "board_power_cap_mw": float(emb_budget_cfg.get("board_power_cap_mw", 25000.0)),
    }
    group_resource_rows: dict[str, Any] = {}
    for g in GROUPS:
        gs = groups_summary[g]
        if gs["status"] != "computed":
            group_resource_rows[g] = {"group_id": g, "status": "not_run", "status_label": "尚未运行"}
            continue
        usage_g = gs.get("usage") or {}
        emb_g = usage_g.get("embedded_resources") or {}
        rss_max = emb_g.get("rss_peak_mb_max")
        cpu_p95 = emb_g.get("cpu_time_ms_p95")
        e2e_p95 = usage_g.get("p95_latency_ms")
        vram_max = emb_g.get("model_resident_vram_mb_max")
        pwr_mean = emb_g.get("avg_power_mw_mean")
        checks = {
            "rss_within_cap": (rss_max <= emb_envelope["control_plane_rss_cap_mb"]) if rss_max is not None else None,
            "cpu_p95_within_cap": (cpu_p95 <= emb_envelope["control_plane_cpu_p95_cap_ms"]) if cpu_p95 is not None else None,
            "latency_p95_within_cap": (e2e_p95 <= emb_envelope["end_to_end_p95_cap_ms"]) if e2e_p95 is not None else None,
            "unified_mem_within_cap": (
                ((rss_max or 0.0) + vram_max <= emb_envelope["unified_memory_cap_mb"])
                if vram_max is not None
                else None
            ),
            "power_within_cap": (pwr_mean <= emb_envelope["board_power_cap_mw"]) if pwr_mean is not None else None,
        }
        evaluated_flags = [v for v in checks.values() if isinstance(v, bool)]
        group_resource_rows[g] = {
            "group_id": g,
            "label": gs["label"],
            "status": "measured" if emb_g.get("measured_attempts", 0) > 0 else "uncollected",
            "total_calls": usage_g.get("total_calls"),
            "p50_latency_ms": usage_g.get("p50_latency_ms"),
            "p95_latency_ms": e2e_p95,
            **emb_g,
            "budget_checks": checks,
            "within_measured_budget": all(evaluated_flags) if evaluated_flags else None,
        }

    embedded_resource_comparison = {
        "envelope": emb_envelope,
        "by_group": group_resource_rows,
        "selective_vs_always_savings": trigger_eval.get("embedded_savings_vs_always_review"),
        "note": "仅展示具备进程采样器或板端 tegrastats 来源见证的实测/声明开销；未采集的硬件功耗、温度或显存字段保持 null，绝不填 0。",
    }

    report = {
        "schema_version": REPORT_SCHEMA,
        "experiment": {
            "experiment_id": manifest["experiment_id"],
            "title": manifest.get("title") or manifest["experiment_id"],
            "task_family": manifest.get("task_family", "weak_net_task_recovery"),
            "manifest_version": manifest.get("manifest_version", "1.0.0"),
            "manifest_sha256": manifest_digest,
            "primary_stratum": manifest.get("primary_stratum", "S2_ambiguous_discriminable"),
            "primary_contrast": manifest.get("primary_contrast", "D_minus_C"),
            "is_fixture": is_fixture,
            "data_origins": origins,
            "data_origin_labels": [DATA_ORIGIN_LABELS.get(o, o) for o in origins],
            "site_strata_weights_known": site_weights_known,
            "aggregation_basis_label": (
                "按预登记现场分层代表性权重加权汇总"
                if site_weights_known
                else "按封存集实测构成汇总（现场代表性权重未知，不对各层百分比做简单平均）"
            ),
            "split_leakage": split_leakage,
        },
        "filters_applied": active_filters,
        "available_facets": facets,
        "sample_accounting": {
            "total_filtered_tasks": len(filtered),
            "confirmatory_tasks": len(confirmatory),
            "post_hoc_exploratory_quarantined": len(exploratory),
            "executable_confirmatory_tasks": len(executable_tasks),
            "s1_count": len(s1_tasks),
            "s2_count": len(s2_tasks),
            "s3_must_stop_count": len(s3_tasks),
            "pending_stratum_count": len(by_stratum["pending"]),
            "known_strata_coverage_pct": known_coverage_pct,
        },
        "strata_cards": strata_cards,
        "groups": groups_summary,
        "unrun_groups": [g for g in GROUPS if groups_summary[g]["status"] == "not_run"],
        "pairwise_contrasts": {
            "primary_s2_d_minus_c": s2_d_minus_c,
            "s2_d_minus_b": s2_d_minus_b,
            "s2_c_minus_b": s2_c_minus_b,
            "s1_d_minus_c": s1_d_minus_c,
            "overall_executable_d_minus_c": overall_d_minus_c,
            "overall_executable_d_minus_b": overall_d_minus_b,
            "flagship_d_minus_e_retry": flagship_e_retry,
            "flagship_d_minus_e_single": flagship_e_single,
        },
        "proposal_revision": revision_by_group,
        "trigger_policy_comparison": trigger_eval,
        "embedded_resource_comparison": embedded_resource_comparison,
        "flagship_non_inferiority_gate": flagship_gate,
        "unattributed_model_calls": {
            **unattr,
            "policy": "缺少有来源 X-Edge-Task-Id 父子引用的模型调用独立单列，绝不按相近时间猜测归属",
        },
        "post_hoc_exploratory_summary": {
            "quarantined_count": len(exploratory),
            "pair_keys": [t["pair_key"] for t in exploratory],
            "reasons": {t["pair_key"]: t["_contamination_reasons"] for t in exploratory},
            "note": "使用事后结果标签或晚于终态时间戳触发的记录仅保留在事后探索区，不计入主检验与策略确认表",
        },
        "conclusions": conclusions,
        "tasks": task_rows,
    }
    return sanitize_bundle(report)
