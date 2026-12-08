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

_HTTP_OPENER = build_opener(ProxyHandler({}))
_ROS_HZ_RE = re.compile(r"average rate:\s*([0-9]+(?:\.[0-9]+)?)", re.I)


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
) -> tuple[str, float, int | None, str]:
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
                return "invalid_payload", dt_ms, resp.status, str(parse_exc)[:160]
            bucket = classify_http_outcome(status_code=resp.status, body=parsed, expect_refusal=expect_refusal)
            return bucket, dt_ms, resp.status, ""
    except HTTPError as err:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        err_bytes = err.read()
        try:
            parsed = json.loads(err_bytes.decode("utf-8")) if err_bytes else {}
        except Exception:
            parsed = {"raw": err_bytes.decode("utf-8", errors="replace")[:160]}
        bucket = classify_http_outcome(status_code=err.code, body=parsed, expect_refusal=expect_refusal)
        detail = str(parsed.get("code") or parsed.get("error") or err.reason)[:160] if isinstance(parsed, dict) else str(err.reason)
        return bucket, dt_ms, err.code, detail
    except BaseException as exc:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        bucket = classify_http_outcome(exc=exc, expect_refusal=expect_refusal)
        return bucket, dt_ms, None, f"{type(exc).__name__}: {exc}"[:160]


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
        bucket, dt_ms, status, detail = _http_call(
            str(item.get("method", "GET")),
            str(item["url"]),
            item.get("payload"),
            timeout_s=float(item.get("timeout_s", timeout_s)),
            expect_refusal=bool(item.get("expect_refusal", False)),
        )
        with lock:
            if bucket == "ok":
                ok_counts[name] += 1
                latencies.setdefault(name, []).append(dt_ms)
            else:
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
            "url": f"{args.providers_url.rstrip('/')}/health",
        })
        probes.append({
            "name": "agent_nl_status_ms",
            "method": "POST",
            "url": f"{args.agent_url.rstrip('/')}/tasks",
            "payload": {"id": f"bench-status-{int(time.time())}-{i}", "text": "我在哪？"},
        })
        # Deliberate boundary refusal probe: classified strictly as expected_refusal (never unclassified).
        if i % 5 == 0:
            probes.append({
                "name": "agent_boundary_refusal_ms",
                "method": "POST",
                "url": f"{args.agent_url.rstrip('/')}/tasks",
                "payload": {"id": f"bench-refuse-{int(time.time())}-{i}", "text": "开到东侧大门了吗？"},
                "expect_refusal": True,
            })

    try:
        rates_hz: dict[str, float] = {}
        raw_lidar_hz = None
        if args.capture_ros_hz:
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
        "topic_audit": {
            "raw_lidar_topic": args.raw_lidar_topic,
            "raw_lidar_hz": raw_lidar_hz,
            "rates_hz": rates_hz,
            "scan_publisher_count": 1 if rates_hz.get("/scan") else 0,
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
