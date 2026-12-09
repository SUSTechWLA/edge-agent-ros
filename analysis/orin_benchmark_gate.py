"""Deterministic Orin NX benchmark & tegrastats gate auditor (SDD-085 / SDD-090).

Evaluates raw board benchmark artifacts (`baseline-before.json`,
`round2-optimized-final.json`) and optional Jetson `tegrastats` telemetry lines
against declared acceptance gates without hand-waving prose.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any

_RAM_RE = re.compile(r"\bRAM\s+(\d+)/(\d+)MB\b", re.I)
_TEMP_RE = re.compile(r"\b([A-Za-z0-9_]+)@([+-]?\d+(?:\.\d+)?)C\b")
_POWER_RE = re.compile(r"\b(VDD_IN|POM_5V_IN|VIN_SYS_5V0)\s+(\d+)mW(?:/(\d+)mW)?\b", re.I)


def parse_tegrastats_line(line: str) -> dict[str, Any] | None:
    """Parse one Jetson `tegrastats` output line into RAM, rail power (mW), and sensor temperatures (C)."""
    if not isinstance(line, str) or not line.strip():
        return None
    ram_m = _RAM_RE.search(line)
    temps = {m.group(1).lower(): float(m.group(2)) for m in _TEMP_RE.finditer(line)}
    powers = {
        m.group(1).upper(): {
            "inst_mw": int(m.group(2)),
            "avg_mw": int(m.group(3)) if m.group(3) is not None else int(m.group(2)),
        }
        for m in _POWER_RE.finditer(line)
    }
    if not ram_m and not temps and not powers:
        return None
    out: dict[str, Any] = {"temperatures_c": temps, "rails_mw": powers}
    if ram_m:
        out["ram_used_mb"] = int(ram_m.group(1))
        out["ram_total_mb"] = int(ram_m.group(2))
    return out


def summarize_tegrastats(lines: list[str]) -> dict[str, Any]:
    """Aggregate parsed `tegrastats` samples into peak RAM, peak junction temp, and board power."""
    samples = [p for p in (parse_tegrastats_line(ln) for ln in (lines or [])) if p is not None]
    if not samples:
        return {"sample_count": 0, "available": False}
    max_ram_mb = max((s.get("ram_used_mb", 0) for s in samples), default=0)
    total_ram_mb = max((s.get("ram_total_mb", 0) for s in samples), default=0)
    max_temp_c = max(
        (temp for s in samples for temp in (s.get("temperatures_c") or {}).values()),
        default=None,
    )
    board_powers = [
        rail["inst_mw"]
        for s in samples
        for name, rail in (s.get("rails_mw") or {}).items()
        if name in ("VDD_IN", "POM_5V_IN", "VIN_SYS_5V0")
    ]
    return {
        "sample_count": len(samples),
        "available": True,
        "peak_ram_used_mb": max_ram_mb,
        "ram_total_mb": total_ram_mb,
        "peak_temp_c": round(float(max_temp_c), 2) if max_temp_c is not None else None,
        "peak_power_mw": max(board_powers) if board_powers else None,
        "mean_power_mw": round(sum(board_powers) / len(board_powers), 1) if board_powers else None,
    }


_MEM_MIB_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(KiB|MiB|GiB|kB|MB|GB)", re.I)


def _parse_mem_mib(raw: str) -> float:
    m = _MEM_MIB_RE.search(str(raw or ""))
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit in ("gib", "gb"):
        return val * 1024.0
    if unit in ("kib", "kb"):
        return val / 1024.0
    return val


def _extract_idle_totals(doc: dict[str, Any]) -> tuple[float, float]:
    steady = doc.get("idle_steady_state") or {}
    if "mean_edge_cpu_pct" in steady and "mean_edge_mem_mib" in steady:
        return float(steady["mean_edge_cpu_pct"]), float(steady["mean_edge_mem_mib"])
    idle = doc.get("idle_resources") or doc.get("container_resources") or {}
    if "total_edge_cpu_pct" in idle and "total_edge_mem_mib" in idle:
        return float(idle["total_edge_cpu_pct"]), float(idle["total_edge_mem_mib"])
    containers = idle.get("containers") or doc.get("containers")
    if isinstance(containers, dict):
        cpu = sum(float(v.get("cpu_pct", 0.0)) for k, v in containers.items() if "livox" not in k)
        mem = sum(float(v.get("mem_mib", 0.0)) for k, v in containers.items() if "livox" not in k)
        return cpu, mem
    if isinstance(containers, list):
        cpu = 0.0
        mem = 0.0
        for row in containers:
            if not isinstance(row, dict):
                continue
            name = str(row.get("Name") or row.get("name") or "")
            if "livox" in name:
                continue
            cpu_raw = str(row.get("CPUPerc") or row.get("cpu_pct") or "0").rstrip("%")
            cpu += float(cpu_raw or 0.0)
            mem += _parse_mem_mib(str(row.get("MemUsage") or ""))
        return round(cpu, 2), round(mem, 2)
    return 0.0, 0.0


EXPECTED_REFUSAL_ERROR_CLASSES = frozenset({
    "expected_refusal",
    "expected_boundary_refusal",
    "expected_4xx_refusal",
})


def _extract_raw_and_filtered_lidar_hz(topic_audit: dict[str, Any]) -> tuple[float | None, float]:
    rates = topic_audit.get("rates_hz") or {}
    filtered = float(rates.get("/livox/front_filt") or rates.get("/livox/lidar_front/filtered") or 0.0)
    raw = topic_audit.get("raw_lidar_hz")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)) and float(raw) > 0:
        return float(raw), filtered
    for key, val in rates.items():
        lk = str(key).lower()
        if ("/livox/lidar" in lk or lk == "/livox/front_raw") and "filt" not in lk:
            if isinstance(val, (int, float)) and not isinstance(val, bool) and float(val) > 0:
                return float(val), filtered
    return None, filtered


def evaluate_orin_benchmark(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    tegrastats_lines: list[str] | None = None,
    min_cpu_reduction_pct: float = 70.0,
    min_mem_reduction_pct: float = 50.0,
    target_scan_hz: float = 10.0,
    scan_hz_tolerance: float = 1.5,
    max_route_p95_ms: float = 50.0,
    max_temp_c: float = 85.0,
    max_power_mw: int = 25000,
) -> dict[str, Any]:
    """Audit raw Orin NX benchmark JSONs against explicit SDD-085/SDD-090 gates."""
    base_cpu, base_mem = _extract_idle_totals(baseline)
    cand_cpu, cand_mem = _extract_idle_totals(candidate)
    cpu_red_pct = round((1.0 - cand_cpu / base_cpu) * 100.0, 2) if base_cpu > 0 else 0.0
    mem_red_pct = round((1.0 - cand_mem / base_mem) * 100.0, 2) if base_mem > 0 else 0.0

    topic_audit = candidate.get("topic_audit") or {}
    rates = topic_audit.get("rates_hz") or {}
    scan_hz = float(rates.get("/scan", 0.0))
    raw_lidar_hz, filtered_lidar_hz = _extract_raw_and_filtered_lidar_hz(topic_audit)
    upstream_lidar_hz = filtered_lidar_hz
    raw_scan_pub = topic_audit.get("scan_publisher_count")
    scan_pub_cnt = raw_scan_pub if type(raw_scan_pub) is int else None

    if abs(scan_hz - target_scan_hz) <= scan_hz_tolerance:
        scan_bottleneck = "none"
    elif raw_lidar_hz is not None:
        if raw_lidar_hz < (target_scan_hz - scan_hz_tolerance):
            scan_bottleneck = "upstream_driver"
        elif filtered_lidar_hz > 0 and filtered_lidar_hz < (target_scan_hz - scan_hz_tolerance):
            scan_bottleneck = "coalesce_or_filter"
        else:
            scan_bottleneck = "scan_fusion"
    elif filtered_lidar_hz > 0 and abs(scan_hz - filtered_lidar_hz) <= 0.25:
        scan_bottleneck = "unobserved_raw_upstream_matched_filtered"
    else:
        scan_bottleneck = "scan_fusion"

    workload = candidate.get("active_workload") or {}
    counters = workload.get("counters") or {}
    raw_errors = counters.get("errors")
    if type(raw_errors) is not int or raw_errors < 0:
        raw_errors = None
    error_breakdown = workload.get("error_breakdown")
    has_classified_errors = (isinstance(error_breakdown, dict)
                             and all(type(v) is int and v >= 0 for v in error_breakdown.values())
                             and sum(error_breakdown.values()) == raw_errors)
    expected_refusal_count = (
        sum(v for k, v in error_breakdown.items() if str(k) in EXPECTED_REFUSAL_ERROR_CLASSES)
        if has_classified_errors else 0
    )
    real_failure_count = (raw_errors - expected_refusal_count) if (has_classified_errors and raw_errors is not None) else raw_errors
    if raw_errors is None:
        err_status = "NOT_RECORDED"
    elif raw_errors == 0:
        err_status = "PASS"
    elif has_classified_errors and real_failure_count == 0:
        err_status = "PARTIAL"
    else:
        err_status = "FAIL"

    route_p95 = float(((workload.get("latencies_ms") or {}).get("route_400x400_ms") or {}).get("p95", math.inf))
    tegra = summarize_tegrastats(tegrastats_lines or [])
    missing = [name for name in ("peak_temp_c", "peak_power_mw") if tegra.get(name) is None]
    if missing:
        thermal_status = "FAIL" if tegrastats_lines is not None else "NOT_RECORDED"
        thermal_reason = "missing " + ", ".join(missing)
    else:
        within_limits = tegra["peak_temp_c"] <= max_temp_c and tegra["peak_power_mw"] <= max_power_mw
        thermal_status = "PASS" if within_limits else "FAIL"
        thermal_reason = "within board limits" if within_limits else "board limit exceeded"

    gates: dict[str, dict[str, Any]] = {
        "single_scan_publisher": {
            "status": "PASS" if scan_pub_cnt == 1 else "FAIL",
            "observed": scan_pub_cnt,
            "required": 1,
        },
        "scan_rate_hz": {
            "status": (
                "PASS"
                if abs(scan_hz - target_scan_hz) <= scan_hz_tolerance
                else ("PARTIAL" if upstream_lidar_hz > 0 and abs(scan_hz - upstream_lidar_hz) <= 0.25 else "FAIL")
            ),
            "observed_hz": scan_hz,
            "raw_lidar_hz": raw_lidar_hz,
            "filtered_lidar_hz": filtered_lidar_hz,
            "upstream_lidar_hz": upstream_lidar_hz,
            "target_hz": target_scan_hz,
            "bottleneck_stage": scan_bottleneck,
            "note": (
                "matches_upstream_1_to_1_but_below_target_hz"
                if abs(scan_hz - target_scan_hz) > scan_hz_tolerance and upstream_lidar_hz > 0 and abs(scan_hz - upstream_lidar_hz) <= 0.25
                else "ok"
            ),
        },
        "idle_cpu_reduction": {
            "status": ("NOT_RECORDED" if min(base_cpu, cand_cpu) <= 0 else
                       "PASS" if cpu_red_pct >= min_cpu_reduction_pct else ("PARTIAL" if cpu_red_pct >= 60.0 else "FAIL")),
            "observed_pct": cpu_red_pct,
            "required_pct": min_cpu_reduction_pct,
            "baseline_cpu_pct": round(base_cpu, 2),
            "candidate_cpu_pct": round(cand_cpu, 2),
        },
        "idle_memory_reduction": {
            "status": ("NOT_RECORDED" if min(base_mem, cand_mem) <= 0 else
                       "PASS" if mem_red_pct >= min_mem_reduction_pct else "FAIL"),
            "observed_pct": mem_red_pct,
            "required_pct": min_mem_reduction_pct,
            "baseline_mem_mib": round(base_mem, 2),
            "candidate_mem_mib": round(cand_mem, 2),
        },
        "route_400x400_p95_ms": {
            "status": "PASS" if math.isfinite(route_p95) and route_p95 <= max_route_p95_ms else "FAIL",
            "observed_ms": route_p95 if math.isfinite(route_p95) else None,
            "max_ms": max_route_p95_ms,
        },
        "workload_error_accounting": {
            "status": err_status,
            "observed_errors": raw_errors,
            "classified": bool(raw_errors == 0 or has_classified_errors),
            "expected_refusal_count": expected_refusal_count if has_classified_errors else 0,
            "real_failure_count": real_failure_count,
            "error_breakdown": dict(error_breakdown) if has_classified_errors else None,
        },
        "board_thermal_and_power": {
            "status": thermal_status,
            "reason": thermal_reason,
            "missing_fields": missing,
            "summary": tegra,
        },
    }

    statuses = [g["status"] for g in gates.values()]
    overall = "PASS" if all(s == "PASS" for s in statuses) else ("FAIL" if any(s == "FAIL" for s in statuses) else "PARTIAL")
    return {
        "overall_verdict": overall,
        "scope": "edge_containers_plus_tegrastats" if tegra["available"] else "edge_containers_only",
        "gates": gates,
    }


def evaluate_artifact_files(baseline_path: str | Path, candidate_path: str | Path, tegrastats_path: str | Path | None = None) -> dict[str, Any]:
    base_doc = json.loads(Path(baseline_path).read_text(encoding="utf-8-sig"))
    cand_doc = json.loads(Path(candidate_path).read_text(encoding="utf-8-sig"))
    lines = Path(tegrastats_path).read_text(encoding="utf-8-sig").splitlines() if tegrastats_path is not None else None
    return evaluate_orin_benchmark(base_doc, cand_doc, tegrastats_lines=lines)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--tegrastats", type=Path, help="Raw log from the same board and workload window")
    args = parser.parse_args()
    report = evaluate_artifact_files(args.baseline, args.candidate, args.tegrastats)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    raise SystemExit(0 if report["overall_verdict"] == "PASS" else 1)
