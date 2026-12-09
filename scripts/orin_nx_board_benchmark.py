"""Deterministic Orin NX full-board workload, 3-stage scan rate & tegrastats collector (SDD-085 / SDD-090 P1-4).

Runs the concurrent Orin NX verification workload against live local endpoints (Agent, Survey
providers, Console), classifies every non-200 / failed call into explicit error buckets
(`expected_refusal`, `http_503_backpressure`, `timeout`, `connection_error`,
`resource_starvation`, `unexpected_5xx`, `invalid_payload`), optionally captures same-window
`tegrastats`, Docker container stats, host SLAM/vision processes, and 3-stage LiDAR/scan topic
rates (`raw_lidar_hz`, `filtered_lidar_hz`, `/scan`), and evaluates the result via
`analysis/orin_benchmark_gate.py`.

Zero external Python dependencies (stdlib only); zero LLM calls.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.orin_benchmark_gate import evaluate_orin_benchmark  # noqa: E402
from edge_contracts.occupancy import pack_grid_wire  # noqa: E402

_HTTP_OPENER = build_opener(ProxyHandler({}))
_ROS_HZ_RE = re.compile(r"average rate:\s*([0-9]+(?:\.[0-9]+)?)", re.I)
_ROS_PUB_COUNT_RE = re.compile(r"Publisher count:\s*(\d+)", re.I)
TERMINAL_TASK_STATES = frozenset({"SUCCEEDED", "BLOCKED", "FAILED", "CANCELED", "RECOVERY_REQUIRED"})


def normalize_agent_tasks_url(agent_url: str) -> str:
    """Resolve bare host (:8090) or /agent prefix into the canonical /agent/tasks endpoint."""
    base = str(agent_url or "").rstrip("/")
    if base.endswith("/agent/tasks"):
        return base
    if base.endswith("/agent"):
        return f"{base}/tasks"
    return f"{base}/agent/tasks"


def build_400x400_route_probe_payload() -> dict[str, Any]:
    """Build a deterministic 400x400 (20m x 20m @ 0.05m) corridor route workload with obstacle detours."""
    width = 400
    height = 400
    cells = [0] * (width * height)
    # Perimeter walls + staggered interior obstacle ribs forcing a realistic 400x400 corridor A* search
    for x in range(width):
        cells[x] = 100
        cells[(height - 1) * width + x] = 100
    for y in range(height):
        cells[y * width] = 100
        cells[y * width + (width - 1)] = 100
    for y in range(50, 92):
        for dx in range(96, 102):
            cells[y * width + dx] = 100
    packed = pack_grid_wire({
        "frame": "map",
        "origin": [0.0, 0.0, 0.0],
        "width": width,
        "height": height,
        "resolution": 0.05,
        "cells": cells,
    })
    return {
        "published_grid": packed,
        "live_grid": packed,
        "pose": [4.0, 3.5],
        "goal": [6.5, 4.0],
        "bounds": [0.0, 0.0, 20.0, 20.0],
        "footprint_radius": 0.30,
        "clearance_margin_m": 0.20,
        "max_step": 1.2,
        "execution_mode": "continuous_path",
    }


def load_release_binding(manifest_path: Path | None) -> dict[str, Any]:
    """Bind a board benchmark sample to the active immutable OCI release manifest & site posture."""
    if manifest_path is None or not manifest_path.is_file():
        return {"bound": False, "manifest_path": str(manifest_path) if manifest_path else None}
    import hashlib

    raw_bytes = manifest_path.read_bytes()
    doc = json.loads(raw_bytes.decode("utf-8-sig"))
    img = doc.get("image") if isinstance(doc.get("image"), dict) else {}
    return {
        "bound": True,
        "manifest_path": str(manifest_path),
        "manifest_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "schema": doc.get("schema"),
        "release_id": doc.get("release_id"),
        "version": doc.get("version"),
        "source_revision": doc.get("source_revision"),
        "image_ref": img.get("ref"),
        "image_id": img.get("id"),
        "image_repo_digest": img.get("repo_digest"),
        "architecture": img.get("architecture"),
        "site_posture": doc.get("site_posture"),
    }


def classify_http_outcome(
    *,
    status_code: int | None = None,
    body: Any = None,
    exc: BaseException | None = None,
    expect_refusal: bool = False,
) -> str:
    """Classify every probe response or exception into a deterministic error bucket (or 'ok')."""
    if exc is not None:
        if isinstance(exc, (TimeoutError, socket.timeout)):
            return "timeout"
        if isinstance(exc, URLError):
            reason = getattr(exc, "reason", None)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return "timeout"
            return "connection_error"
        if isinstance(exc, (MemoryError, BlockingIOError)):
            return "resource_starvation"
        return "connection_error"

    if status_code is None:
        return "invalid_payload"
    if 200 <= status_code < 300:
        if body is None:
            return "invalid_payload"
        return "ok"
    if status_code == 503:
        return "http_503_backpressure"
    if status_code in (408, 504):
        return "timeout"
    if status_code == 429:
        return "resource_starvation"
    if 400 <= status_code < 500:
        if expect_refusal:
            return "expected_refusal"
        if isinstance(body, dict) and str(body.get("code") or "").startswith(("planner.", "tool.")):
            return "expected_refusal"
        return "unexpected_4xx"
    return "unexpected_5xx"


def summarize_latencies(values_ms: list[float]) -> dict[str, Any]:
    """Compute count/mean/P50/P95/max latency summary in milliseconds."""
    clean = sorted(float(v) for v in values_ms if math.isfinite(float(v)) and float(v) >= 0.0)
    if not clean:
        return {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}

    def pct(p: float) -> float:
        idx = min(len(clean) - 1, max(0, int(math.ceil(p * len(clean))) - 1))
        return round(clean[idx], 2)

    return {
        "count": len(clean),
        "mean": round(sum(clean) / len(clean), 2),
        "p50": pct(0.50),
        "p95": pct(0.95),
        "max": round(clean[-1], 2),
    }


def _http_call(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout_s: float = 5.0,
    expect_refusal: bool = False,
) -> tuple[str, float, int | None, str, Any]:
    t0 = time.perf_counter()
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if raw is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = Request(url, data=raw, headers=headers, method=method)
    try:
        with _HTTP_OPENER.open(req, timeout=timeout_s) as resp:
            body_bytes = resp.read()
            dt_ms = (time.perf_counter() - t0) * 1000.0
            try:
                parsed = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
            except Exception as parse_exc:
                return "invalid_payload", dt_ms, resp.status, str(parse_exc)[:160], None
            bucket = classify_http_outcome(status_code=resp.status, body=parsed, expect_refusal=expect_refusal)
            return bucket, dt_ms, resp.status, "", parsed
    except HTTPError as err:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        err_bytes = err.read()
        try:
            parsed = json.loads(err_bytes.decode("utf-8")) if err_bytes else {}
        except Exception:
            parsed = {"raw": err_bytes.decode("utf-8", errors="replace")[:160]}
        bucket = classify_http_outcome(status_code=err.code, body=parsed, expect_refusal=expect_refusal)
        detail = str(parsed.get("code") or parsed.get("error") or err.reason)[:160] if isinstance(parsed, dict) else str(err.reason)
        return bucket, dt_ms, err.code, detail, parsed
    except BaseException as exc:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        bucket = classify_http_outcome(exc=exc, expect_refusal=expect_refusal)
        return bucket, dt_ms, None, f"{type(exc).__name__}: {exc}"[:160], None


def _await_agent_task_terminal(
    item: dict[str, Any],
    *,
    timeout_s: float = 5.0,
) -> tuple[str, float, float | None, int | None, str]:
    """Submit an Agent task and poll until a verified terminal task state is reached."""
    url = str(item["url"])
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    expect_refusal = bool(item.get("expect_refusal", False))
    task_timeout_s = float(item.get("task_timeout_s", max(timeout_s, 10.0)))
    poll_interval_s = max(0.005, float(item.get("poll_interval_s", 0.025)))

    t0 = time.perf_counter()
    bucket, submit_ms, status, detail, body = _http_call(
        str(item.get("method", "POST")),
        url,
        payload,
        timeout_s=float(item.get("timeout_s", timeout_s)),
        expect_refusal=expect_refusal,
    )
    if bucket != "ok":
        return bucket, submit_ms, None, status, detail
    if not isinstance(body, dict):
        return "invalid_payload", submit_ms, submit_ms, status, "non-object task receipt"

    task_id = str(body.get("id") or payload.get("id") or "").strip()
    state = str(body.get("state") or "").upper()
    poll_base = str(item.get("poll_url") or url)
    deadline = t0 + task_timeout_s

    while state not in TERMINAL_TASK_STATES:
        if not task_id:
            return "invalid_payload", submit_ms, submit_ms, status, "missing task id on non-terminal 202 receipt"
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            total_ms = (time.perf_counter() - t0) * 1000.0
            return "timeout", total_ms, submit_ms, status, f"task {task_id} remained {state or 'PENDING'}"
        time.sleep(min(poll_interval_s, remaining))
        sep = "&" if "?" in poll_base else "?"
        p_bucket, _, p_status, p_detail, p_body = _http_call(
            "GET",
            f"{poll_base}{sep}id={task_id}",
            None,
            timeout_s=min(float(item.get("timeout_s", timeout_s)), max(0.2, deadline - time.perf_counter())),
            expect_refusal=False,
        )
        status = p_status
        if p_bucket != "ok" or not isinstance(p_body, dict):
            total_ms = (time.perf_counter() - t0) * 1000.0
            return (p_bucket if p_bucket != "ok" else "invalid_payload"), total_ms, submit_ms, p_status, p_detail
        body = p_body
        state = str(body.get("state") or "").upper()

    total_ms = (time.perf_counter() - t0) * 1000.0
    if state == "SUCCEEDED":
        if expect_refusal:
            return "unexpected_success_on_refusal", total_ms, submit_ms, status, f"task {task_id} unexpectedly SUCCEEDED"
        return "ok", total_ms, submit_ms, status, ""
    if state == "BLOCKED":
        reason = str((body.get("error") or {}).get("code") or body.get("summary") or "BLOCKED")[:160]
        if expect_refusal:
            return "expected_refusal", total_ms, submit_ms, status, reason
        return "unexpected_task_blocked", total_ms, submit_ms, status, reason
    return "task_terminal_failed", total_ms, submit_ms, status, f"task {task_id} terminal state={state}"


def run_concurrent_probes(
    probes: list[dict[str, Any]],
    *,
    concurrency: int = 4,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Execute a deterministic probe schedule and return latency stats + classified error_breakdown."""
    latencies: dict[str, list[float]] = {}
    ok_counts: Counter[str] = Counter()
    error_breakdown: Counter[str] = Counter()
    error_by_endpoint: dict[str, Counter[str]] = {}
    samples: list[dict[str, Any]] = []
    lock = threading.Lock()

    def run_one(item: dict[str, Any]) -> None:
        name = str(item["name"])
        submit_ms: float | None = None
        if item.get("await_task_terminal"):
            bucket, dt_ms, submit_ms, status, detail = _await_agent_task_terminal(
                item,
                timeout_s=float(item.get("timeout_s", timeout_s)),
            )
        else:
            bucket, dt_ms, status, detail, body = _http_call(
                str(item.get("method", "GET")),
                str(item["url"]),
                item.get("payload"),
                timeout_s=float(item.get("timeout_s", timeout_s)),
                expect_refusal=bool(item.get("expect_refusal", False)),
            )
            expected_state = item.get("expect_body_state")
            if bucket == "ok" and expected_state is not None:
                got_state = body.get("state") if isinstance(body, dict) else None
                if got_state != expected_state:
                    bucket = "invalid_payload"
                    detail = f"expected state={expected_state}, got {got_state!r}"[:160]
        with lock:
            if submit_ms is not None:
                latencies.setdefault("agent_submit_ms", []).append(submit_ms)
            if bucket == "ok":
                ok_counts[name] += 1
                latencies.setdefault(name, []).append(dt_ms)
                if item.get("await_task_terminal"):
                    ok_counts["agent_terminal_succeeded"] += 1
            else:
                if bucket == "expected_refusal" and item.get("await_task_terminal"):
                    latencies.setdefault(name, []).append(dt_ms)
                error_breakdown[bucket] += 1
                error_by_endpoint.setdefault(name, Counter())[bucket] += 1
                if len(samples) < 25:
                    samples.append({
                        "endpoint": name,
                        "bucket": bucket,
                        "status": status,
                        "latency_ms": round(dt_ms, 2),
                        "detail": detail,
                    })

    with ThreadPoolExecutor(max_workers=max(1, int(concurrency))) as pool:
        list(pool.map(run_one, probes))

    total_errors = int(sum(error_breakdown.values()))
    return {
        "counters": {
            **{k: int(v) for k, v in sorted(ok_counts.items())},
            "errors": total_errors,
        },
        "error_breakdown": {k: int(v) for k, v in sorted(error_breakdown.items())},
        "error_by_endpoint": {
            ep: {k: int(v) for k, v in sorted(cnt.items())}
            for ep, cnt in sorted(error_by_endpoint.items())
        },
        "error_samples": samples,
        "latencies_ms": {k: summarize_latencies(v) for k, v in sorted(latencies.items())},
    }


def parse_ros_topic_publisher_count(output: str) -> int | None:
    """Extract real ROS graph publisher count from `ros2 topic info` output."""
    m = _ROS_PUB_COUNT_RE.search(str(output or ""))
    return int(m.group(1)) if m else None


def _sample_ros_topic_publisher_count(topic: str) -> int | None:
    if not shutil.which("ros2"):
        return None
    try:
        res = subprocess.run(
            ["ros2", "topic", "info", topic],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
    except Exception:
        return None
    if res.returncode != 0:
        return None
    return parse_ros_topic_publisher_count(res.stdout)


def _sample_ros_topic_hz(topic: str, window_s: float = 4.0) -> float | None:
    if not shutil.which("ros2"):
        return None
    proc = subprocess.Popen(
        ["ros2", "topic", "hz", topic, "--window", "20"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        time.sleep(max(1.0, window_s))
        proc.terminate()
        out, _ = proc.communicate(timeout=3.0)
    except Exception:
        proc.kill()
        out, _ = proc.communicate()
    matches = _ROS_HZ_RE.findall(out or "")
    return round(float(matches[-1]), 2) if matches else None


def _sample_docker_stats() -> list[dict[str, Any]]:
    if not shutil.which("docker"):
        return []
    res = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{json .}}"],
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    if res.returncode != 0:
        return []
    rows = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-url", default="http://127.0.0.1:8090")
    parser.add_argument("--providers-url", default="http://127.0.0.1:8138")
    parser.add_argument("--console-url", default="http://127.0.0.1:8765")
    parser.add_argument("--raw-lidar-topic", default="/livox/lidar_192_168_123_210")
    parser.add_argument("--filtered-lidar-topic", default="/livox/front_filt")
    parser.add_argument("--scan-topic", default="/scan")
    parser.add_argument("--iterations", type=int, default=25)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout-s", type=float, default=5.0)
    parser.add_argument("--task-timeout-s", type=float, default=12.0,
                        help="End-to-end terminal state timeout for Agent NL tasks")
    parser.add_argument("--release-manifest", type=Path,
                        default=Path("/home/cas/edge-site/current/release-manifest.json"),
                        help="Active site release-manifest.json to bind digest & posture")
    parser.add_argument("--skip-route-400x400", action="store_true",
                        help="Skip 400x400 corridor route planning probe against --providers-url")
    parser.add_argument("--baseline", type=Path, default=None, help="Optional baseline JSON for gate comparison")
    parser.add_argument("--capture-tegrastats", action="store_true", help="Capture same-window tegrastats on Jetson")
    parser.add_argument("--capture-ros-hz", action="store_true", help="Measure 3-stage ROS topic Hz (raw/filtered/scan)")
    parser.add_argument("--output", type=Path, required=True, help="Output JSON artifact path")
    parser.add_argument("--tegrastats-output", type=Path, default=None, help="Optional raw tegrastats log output path")
    args = parser.parse_args(argv)

    tegra_proc = None
    tegra_lines: list[str] | None = None
    if args.capture_tegrastats and shutil.which("tegrastats"):
        tegra_proc = subprocess.Popen(
            ["tegrastats", "--interval", "1000"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    agent_tasks_url = normalize_agent_tasks_url(args.agent_url)
    providers_base = args.providers_url.rstrip("/")
    route_400_payload = None if args.skip_route_400x400 else build_400x400_route_probe_payload()
    run_epoch_ms = int(time.time() * 1000)

    probes: list[dict[str, Any]] = []
    for i in range(max(1, args.iterations)):
        probes.append({
            "name": "console_state_ms",
            "method": "GET",
            "url": f"{args.console_url.rstrip('/')}/api/state",
        })
        probes.append({
            "name": "providers_health_ms",
            "method": "GET",
            "url": f"{providers_base}/health",
        })
        if route_400_payload is not None:
            probes.append({
                "name": "route_400x400_ms",
                "method": "POST",
                "url": f"{providers_base}/route",
                "payload": route_400_payload,
                "expect_body_state": "WAYPOINT",
            })
        probes.append({
            "name": "agent_nl_status_ms",
            "method": "POST",
            "url": agent_tasks_url,
            "payload": {"id": f"bench-status-{run_epoch_ms}-{i}", "text": "我在哪？"},
            "await_task_terminal": True,
            "task_timeout_s": args.task_timeout_s,
        })
        # Deliberate boundary refusal probe: verified to reach terminal BLOCKED without side effects.
        if i % 5 == 0:
            probes.append({
                "name": "agent_boundary_refusal_ms",
                "method": "POST",
                "url": agent_tasks_url,
                "payload": {"id": f"bench-refuse-{run_epoch_ms}-{i}", "text": "开到东侧大门了吗？"},
                "expect_refusal": True,
                "await_task_terminal": True,
                "task_timeout_s": args.task_timeout_s,
            })

    try:
        rates_hz: dict[str, float] = {}
        raw_lidar_hz = None
        scan_publisher_count: int | None = None
        if args.capture_ros_hz:
            scan_publisher_count = _sample_ros_topic_publisher_count(args.scan_topic)
            raw_hz = _sample_ros_topic_hz(args.raw_lidar_topic)
            filt_hz = _sample_ros_topic_hz(args.filtered_lidar_topic)
            scan_hz = _sample_ros_topic_hz(args.scan_topic)
            if raw_hz is not None:
                raw_lidar_hz = raw_hz
                rates_hz[args.raw_lidar_topic] = raw_hz
            if filt_hz is not None:
                rates_hz["/livox/front_filt"] = filt_hz
            if scan_hz is not None:
                rates_hz["/scan"] = scan_hz
        workload = run_concurrent_probes(probes, concurrency=args.concurrency, timeout_s=args.timeout_s)
        containers = _sample_docker_stats()
    finally:
        if tegra_proc is not None:
            tegra_proc.terminate()
            try:
                t_out, _ = tegra_proc.communicate(timeout=3.0)
            except Exception:
                tegra_proc.kill()
                t_out, _ = tegra_proc.communicate()
            tegra_lines = [ln for ln in (t_out or "").splitlines() if ln.strip()]
            if args.tegrastats_output is not None:
                args.tegrastats_output.parent.mkdir(parents=True, exist_ok=True)
                args.tegrastats_output.write_text("\n".join(tegra_lines) + "\n", encoding="utf-8")

    artifact: dict[str, Any] = {
        "captured_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "release_binding": load_release_binding(args.release_manifest),
        "topic_audit": {
            "raw_lidar_topic": args.raw_lidar_topic,
            "raw_lidar_hz": raw_lidar_hz,
            "rates_hz": rates_hz,
            "scan_publisher_count": scan_publisher_count,
        },
        "containers": containers,
        "active_workload": workload,
    }
    if args.baseline is not None and args.baseline.is_file():
        base_doc = json.loads(args.baseline.read_text(encoding="utf-8-sig"))
        artifact["gate_verdict"] = evaluate_orin_benchmark(base_doc, artifact, tegrastats_lines=tegra_lines)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(artifact.get("gate_verdict") or artifact["active_workload"], ensure_ascii=False, indent=2))
    return 0 if not artifact.get("gate_verdict") or artifact["gate_verdict"]["overall_verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
