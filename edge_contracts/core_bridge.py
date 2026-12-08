"""Pure-stdlib contract & HTTP client for the C++20 edge_core bridge (SDD-083).

Zero `rclpy` or third-party dependencies. Enables any top-level Agent runtime
(zero-rclpy Python, C++20 `edge_agent_supervisor`, Go, or Rust) to read live
odometry snapshots and submit/query/cancel missions atomically through the
single authoritative C++20 `edge_core` ledger without spawning an extra DDS
participant or subscribing to high-frequency ROS topics.
"""
from __future__ import annotations

import json
import math
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


class CoreBridgeError(RuntimeError):
    """Structured error raised when communicating with `edge_core` HTTP bridge."""

    def __init__(self, message: str, *, code: str = "core.bridge_unavailable", status: int = 503):
        super().__init__(message)
        self.code = code
        self.status = status


def validate_odometry_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize an odometry snapshot returned by `GET /v1/odometry`."""
    if not isinstance(payload, dict):
        raise CoreBridgeError("invalid odometry payload", code="tool.odom_invalid", status=502)
    for key in ("x", "y", "yaw", "speed"):
        val = payload.get(key)
        if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)):
            raise CoreBridgeError(f"non-finite odometry field: {key}", code="tool.odom_invalid", status=502)
    frame = payload.get("frame")
    source = payload.get("source")
    stamp_ns = payload.get("stamp_ns")
    if not isinstance(frame, str) or not frame or not isinstance(source, str) or not source:
        raise CoreBridgeError("missing odometry frame/source", code="tool.odom_invalid", status=502)
    if not isinstance(stamp_ns, int) or isinstance(stamp_ns, bool) or stamp_ns < 0:
        raise CoreBridgeError("invalid odometry stamp_ns", code="tool.odom_invalid", status=502)
    stamp = payload.get("stamp")
    if not isinstance(stamp, dict):
        stamp = {"sec": int(stamp_ns // 1_000_000_000), "nanosec": int(stamp_ns % 1_000_000_000)}
    snapshot = {
        "source": source,
        "frame": frame,
        "stamp_ns": stamp_ns,
        "stamp": {"sec": int(stamp.get("sec", 0)), "nanosec": int(stamp.get("nanosec", 0))},
        "x": float(payload["x"]),
        "y": float(payload["y"]),
        "yaw": float(payload["yaw"]),
        "speed": float(payload["speed"]),
    }
    rate = payload.get("yaw_rate")
    if type(rate) in (int, float) and math.isfinite(rate):
        snapshot["yaw_rate"] = float(rate)
    return snapshot


def validate_mission_status(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a mission receipt returned by `GET /v1/missions/<id>`."""
    if not isinstance(payload, dict) or not isinstance(payload.get("found"), bool):
        raise CoreBridgeError("invalid mission status payload", code="tool.receipt_invalid", status=502)
    raw_pts = payload.get("points") or []
    if not isinstance(raw_pts, list):
        raise CoreBridgeError("invalid mission evidence points", code="tool.receipt_invalid", status=502)
    points: list[list[float]] = []
    for pt in raw_pts:
        if (not isinstance(pt, (list, tuple)) or len(pt) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in pt)):
            raise CoreBridgeError("non-finite coordinate in mission evidence", code="tool.receipt_invalid", status=502)
        points.append([float(pt[0]), float(pt[1])])
    return {
        "found": bool(payload["found"]),
        "state": str(payload.get("state") or ""),
        "detail": str(payload.get("detail") or ""),
        "verified_count": int(payload.get("verified_count") or 0),
        "points": points,
    }


class CoreBridgeClient:
    """Pure-stdlib HTTP client for C++20 `edge_core` (`CoreHttpBridge`)."""

    def __init__(self, base_url: str, *, timeout_s: float = 4.0) -> None:
        clean = str(base_url or "").strip().rstrip("/")
        if not (clean.startswith("http://") or clean.startswith("https://")):
            raise ValueError(f"invalid core bridge url: {base_url!r}")
        self.base_url = clean
        self.timeout_s = max(0.5, float(timeout_s))

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = self.base_url + path
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read(2 * 1024 * 1024)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise CoreBridgeError("bridge returned non-object JSON", code="core.bridge_protocol", status=502)
            return parsed
        except HTTPError as exc:
            err_body: dict[str, Any] = {}
            try:
                err_body = json.loads(exc.read(65536).decode("utf-8", errors="replace"))
            except Exception:
                pass
            code = str(err_body.get("code") or ("tool.odom_stale" if exc.code == 503 else "core.bridge_error"))
            msg = str(err_body.get("detail") or err_body.get("error") or f"core bridge HTTP {exc.code}")
            raise CoreBridgeError(msg, code=code, status=exc.code) from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise CoreBridgeError(f"edge_core 桥接服务不可达: {exc}", code="core.bridge_unavailable", status=503) from exc

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/v1/health")

    def odometry(self) -> dict[str, Any]:
        return validate_odometry_snapshot(self._request("GET", "/v1/odometry"))

    def submit_mission(self, mission_id: str, waypoints: list[list[float]], *, continuous: bool = False) -> dict[str, Any]:
        payload = {
            "mission_id": str(mission_id),
            "waypoints": [[float(x), float(y)] for x, y in waypoints],
            "continuous": bool(continuous),
        }
        res = self._request("POST", "/v1/missions/submit", payload)
        return {
            "accepted": bool(res.get("accepted")),
            "state": str(res.get("state") or ""),
            "detail": str(res.get("detail") or ""),
        }

    def get_mission(self, mission_id: str) -> dict[str, Any]:
        encoded = quote(str(mission_id), safe="")
        return validate_mission_status(self._request("GET", f"/v1/missions/{encoded}"))

    def cancel_mission(self, mission_id: str) -> dict[str, Any]:
        encoded = quote(str(mission_id), safe="")
        res = self._request("POST", f"/v1/missions/{encoded}/cancel", {})
        return {
            "accepted": bool(res.get("accepted")),
            "state": str(res.get("state") or ""),
            "detail": str(res.get("detail") or ""),
        }
