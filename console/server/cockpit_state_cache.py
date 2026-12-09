"""Versioned /api/state UTF-8 JSON response cache & scan perimeter sector cache (SDD-094).

Pure-stdlib, thread-safe, zero-rclpy helpers eliminating redundant snapshot rebuilds,
360-ray trig bucketing, and repeated ``json.dumps`` serialization under concurrent HUD
polling on Jetson Orin NX.
"""
from __future__ import annotations

import math
import os
import threading
import time
from typing import Any, Callable


def _default_cache_ttl_ms() -> int:
    raw = os.environ.get("EDGE_CONSOLE_STATE_CACHE_MS", "100").strip()
    try:
        return max(0, min(2000, int(raw)))
    except ValueError:
        return 100


class PerimeterSectorCache:
    """Cache 4-sector (front/left/right/rear) 5th-percentile LaserScan clearances by scan identity."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._key: tuple[Any, ...] | None = None
        self._value: dict[str, float | None] = {"front": None, "left": None, "right": None, "rear": None}
        self._hits = 0
        self._misses = 0

    def compute(self, scan: dict[str, Any]) -> dict[str, float | None]:
        if not scan or not scan.get("fresh"):
            return {"front": None, "left": None, "right": None, "rear": None}
        scan_data = scan.get("data") or {}
        ranges = scan_data.get("ranges") or []
        if not ranges:
            return {"front": None, "left": None, "right": None, "rear": None}
        rmin = scan_data.get("range_min") or 0.10
        rmax = scan_data.get("range_max") or 16.0
        amin = scan_data.get("angle_min", -math.pi)
        ainc = scan_data.get("angle_increment") or ((2.0 * math.pi) / max(1, len(ranges)))
        cache_key = (id(ranges), len(ranges), scan.get("stamp_s"), rmin, rmax, amin, ainc)
        with self._lock:
            if self._key == cache_key:
                self._hits += 1
                return dict(self._value)

        perimeter: dict[str, float | None] = {"front": None, "left": None, "right": None, "rear": None}
        buckets: dict[str, list[float]] = {"front": [], "left": [], "right": [], "rear": []}
        for i, v in enumerate(ranges):
            if v is None or not math.isfinite(v) or v < rmin or v >= rmax:
                continue
            ang = math.atan2(math.sin(amin + i * ainc), math.cos(amin + i * ainc))
            deg = math.degrees(ang)
            if -45.0 <= deg <= 45.0:
                buckets["front"].append(v)
            elif 45.0 < deg <= 135.0:
                buckets["left"].append(v)
            elif -135.0 <= deg < -45.0:
                buckets["right"].append(v)
            else:
                buckets["rear"].append(v)
        for k, vals in buckets.items():
            if vals:
                vals.sort()
                perimeter[k] = round(vals[max(0, int(len(vals) * 0.05))], 2)

        with self._lock:
            self._key = cache_key
            self._value = perimeter
            self._misses += 1
        return dict(perimeter)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"hits": self._hits, "misses": self._misses}


class _InflightStateBuild:
    """Singleflight slot coalescing concurrent uncached ``/api/state`` snapshot builds (SDD-095 P2-5)."""

    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: bytes | None = None
        self.error: BaseException | None = None


class StateResponseCache:
    """Thread-safe versioned short-TTL cache of pre-encoded ``/api/state`` UTF-8 JSON bytes.

    Any ROS state mutation or clock reset bumps ``version`` or calls ``invalidate()``,
    ensuring stale responses are never served after state changes while bursting HUD
    polls reuse pre-encoded UTF-8 payloads in <0.1 ms and concurrent cold misses on
    the same ``(version, variant)`` coalesce into a single ``builder()`` call.
    """

    def __init__(self, ttl_ms: int | None = None) -> None:
        self._ttl_ms = _default_cache_ttl_ms() if ttl_ms is None else max(0, int(ttl_ms))
        self._lock = threading.Lock()
        self._version: int | None = None
        self._variant: tuple[Any, ...] | None = None
        self._built_mono: float = 0.0
        self._payload: bytes | None = None
        self._inflight: dict[tuple[int, tuple[Any, ...]], _InflightStateBuild] = {}
        self._hits: int = 0
        self._misses: int = 0
        self._coalesced: int = 0
        self._invalidations: int = 0
        self._invalidation_epoch: int = 0

    @property
    def ttl_ms(self) -> int:
        return self._ttl_ms

    def invalidate(self) -> None:
        with self._lock:
            self._payload = None
            self._version = None
            self._variant = None
            self._invalidations += 1
            self._invalidation_epoch += 1

    def get_or_build(
        self,
        *,
        version: int,
        variant: tuple[Any, ...],
        builder: Callable[[], bytes],
        now: float | None = None,
    ) -> bytes:
        ttl_s = self._ttl_ms * 0.001
        if ttl_s <= 0.0:
            return builder()
        ts = time.monotonic() if now is None else float(now)
        key = (version, variant)
        follower_slot: _InflightStateBuild | None = None
        leader_slot: _InflightStateBuild | None = None
        with self._lock:
            if (
                self._payload is not None
                and self._version == version
                and self._variant == variant
                and (ts - self._built_mono) <= ttl_s
            ):
                self._hits += 1
                return self._payload
            existing = self._inflight.get(key)
            if existing is not None:
                self._hits += 1
                self._coalesced += 1
                follower_slot = existing
            else:
                leader_slot = _InflightStateBuild()
                self._inflight[key] = leader_slot
                self._misses += 1
            start_epoch = self._invalidation_epoch

        if follower_slot is not None:
            follower_slot.event.wait()
            if follower_slot.error is not None:
                raise follower_slot.error
            assert follower_slot.result is not None
            return follower_slot.result

        assert leader_slot is not None
        try:
            built = builder()
        except BaseException as exc:
            with self._lock:
                self._inflight.pop(key, None)
                leader_slot.error = exc
                leader_slot.event.set()
            raise

        done_ts = time.monotonic() if now is None else float(now)
        with self._lock:
            # Only cache if no invalidation occurred during build and not superseded by a newer version
            if self._invalidation_epoch == start_epoch and (self._version is None or version >= self._version):
                self._version = version
                self._variant = variant
                self._built_mono = done_ts
                self._payload = built
            self._inflight.pop(key, None)
            leader_slot.result = built
            leader_slot.event.set()
        return built

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "coalesced": self._coalesced,
                "invalidations": self._invalidations,
                "ttl_ms": self._ttl_ms,
            }
