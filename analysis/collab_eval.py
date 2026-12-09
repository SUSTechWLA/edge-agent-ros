"""Offline deterministic recomputation CLI for Multi-Model Collaboration Evaluation (SDD-096).

Shares `edge_contracts.collab_eval` with Console HTTP APIs so offline JSON exports and browser
views produce identical metrics bit-for-bit.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge_contracts.collab_eval import build_task_drilldown, evaluate_bundle, sanitize_bundle, validate_bundle


def recompute_file(
    bundle_path: Path,
    *,
    filters: dict[str, str] | None = None,
    drilldown_pair_key: str | None = None,
) -> dict:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    validate_bundle(bundle)
    report = evaluate_bundle(bundle, filters=filters)
    if drilldown_pair_key:
        report["selected_drilldown"] = build_task_drilldown(bundle, drilldown_pair_key)
    return sanitize_bundle(report)


def _format_brief(report: dict) -> str:
    exp = report["experiment"]
    acc = report["sample_accounting"]
    s2 = report["pairwise_contrasts"]["primary_s2_d_minus_c"]
    overall = report["pairwise_contrasts"]["overall_executable_d_minus_c"]
    trig = report["trigger_policy_comparison"]
    lines = [
        f"Experiment: {exp['experiment_id']} ({exp['title']}) [fixture={exp['is_fixture']}]",
        f"Manifest SHA256: {exp['manifest_sha256']}",
        f"Confirmatory tasks: {acc['confirmatory_tasks']} (S1={acc['s1_count']}, S2={acc['s2_count']}, "
        f"S3_must_stop={acc['s3_must_stop_count']}, pending={acc['pending_stratum_count']}, "
        f"post_hoc_quarantined={acc['post_hoc_exploratory_quarantined']})",
        f"Unrun groups: {', '.join(report['unrun_groups']) or 'none'}",
        f"Primary S2 (D - C): {s2['empirical_diff_pp']} pp | net recoveries={s2['net_additional_recoveries']} "
        f"| 4-cell=({s2['both_succeeded']}, {s2['treatment_only_succeeded']}, "
        f"{s2['control_only_succeeded']}, {s2['both_failed']})",
        f"Overall Executable (D - C): {overall['empirical_diff_pp']} pp | net recoveries={overall['net_additional_recoveries']}",
    ]
    if trig.get("status") in ("computed", "partial_missing_pairs"):
        lines.append(
            f"Selective Trigger Policy ({trig['estimation_mode_label']}): "
            f"trigger_rate={trig['trigger_rate_pct']}% | "
            f"net_recoveries_vs_{trig['baseline_group']}={trig['net_additional_recoveries_vs_baseline']}"
        )
    rev_d = (report.get("proposal_revision") or {}).get("D")
    if rev_d and rev_d.get("net_revision_pp") is not None:
        lines.append(
            f"D Net Proposal Revision: {rev_d['net_revision_pp']} pp "
            f"(rescued={rev_d['c01_rescued']}, broken={rev_d['c10_broken']}, judged={rev_d['judged_count']})"
        )
    lines.append(f"Conclusion (Communication): {report['conclusions']['communication_gain_verdict']['summary']}")
    lines.append(f"Conclusion (Product/Flagship): {report['conclusions']['product_and_flagship_verdict']['summary']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True, help="Path to edge.collab_eval.bundle.v1 JSON file")
    parser.add_argument("--output", type=Path, help="Optional path to write full JSON evaluation report")
    parser.add_argument("--split", default="", help="Optional split filter (dev / sealed)")
    parser.add_argument("--site-id", default="", help="Optional site_id filter")
    parser.add_argument("--template-family-id", default="", help="Optional template_family_id filter")
    parser.add_argument("--environment", default="", help="Optional data_origin filter")
    parser.add_argument("--model-version", default="", help="Optional model_version filter")
    parser.add_argument("--budget-tier", default="", help="Optional budget_tier filter")
    parser.add_argument("--stratum", default="", help="Optional stratum filter")
    parser.add_argument("--drilldown", default="", help="Optional pair_key to include single-task drilldown")
    parser.add_argument("--brief", action="store_true", help="Print human-readable executive summary instead of full JSON")
    args = parser.parse_args(argv)

    filters = {
        "split": args.split,
        "site_id": args.site_id,
        "template_family_id": args.template_family_id,
        "environment": args.environment,
        "model_version": args.model_version,
        "budget_tier": args.budget_tier,
        "stratum": args.stratum,
    }
    report = recompute_file(args.bundle, filters=filters, drilldown_pair_key=args.drilldown or None)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.brief:
        print(_format_brief(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
