"""Cross-platform OS process & I/O resource sampler for embedded evaluation (SDD-096).

Uses pure Python stdlib (`ctypes` on Windows, `/proc/self/status` + `resource` on Linux,
`time.process_time_ns`, `tracemalloc`, and SQLite file/WAL byte deltas) with zero third-party
dependencies so embedded control-plane CPU, RSS, heap, IPC, and WAL overhead are measured honestly.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import time
import tracemalloc
import uuid
from typing import Any


def read_process_rss_mb() -> tuple[float | None, float | None]:
    """Return `(current_rss_mb, peak_rss_mb)` from OS kernel counters."""
    if sys.platform == "win32":
        try:
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(
                handle,
                ctypes.byref(counters),
                counters.cb,
            )
            if not ok:
                ok = ctypes.windll.kernel32.K32GetProcessMemoryInfo(
                    handle,
                    ctypes.byref(counters),
                    counters.cb,
                )
            if ok:
                cur = round(counters.WorkingSetSize / (1024.0 * 1024.0), 3)
                peak = round(counters.PeakWorkingSetSize / (1024.0 * 1024.0), 3)
                return (cur, peak)
        except Exception:
            return (None, None)
        return (None, None)

    status_path = Path("/proc/self/status")
    if status_path.is_file():
        try:
            cur_kb = None
            hwm_kb = None
            for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        cur_kb = int(parts[1])
                elif line.startswith("VmHWM:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        hwm_kb = int(parts[1])
            cur_mb = round(cur_kb / 1024.0, 3) if cur_kb is not None else None
            peak_mb = round(hwm_kb / 1024.0, 3) if hwm_kb is not None else cur_mb
            return (cur_mb, peak_mb)
        except OSError:
            return (None, None)
    return (None, None)


def sqlite_total_bytes(*db_paths: Path) -> int:
    total = 0
    for db in db_paths:
        if not isinstance(db, Path):
            continue
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(str(db) + suffix)
            try:
                if candidate.is_file():
                    total += candidate.stat().st_size
            except OSError:
                continue
    return total


class AttemptResourceSampler:
    """Context manager measuring CPU ms, RSS MiB, Python heap peak KiB, IPC HTTP bytes, and WAL bytes."""

    def __init__(self, *, db_paths: tuple[Path, ...] = ()) -> None:
        self._db_paths = db_paths
        self._ipc_bytes = 0
        self._started_wall_ns = 0
        self._started_cpu_ns = 0
        self._rss_before: float | None = None
        self._wal_before = 0
        self._started_tracemalloc = False
        self._heap_base = 0
        self.result: dict[str, Any] = {}

    def record_ipc_bytes(self, byte_count: int) -> None:
        if isinstance(byte_count, int) and byte_count > 0:
            self._ipc_bytes += byte_count

    def __enter__(self) -> "AttemptResourceSampler":
        if not tracemalloc.is_tracing():
            tracemalloc.start()
            self._started_tracemalloc = True
        cur_heap, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        self._heap_base = cur_heap
        self._rss_before, _ = read_process_rss_mb()
        self._wal_before = sqlite_total_bytes(*self._db_paths)
        self._started_wall_ns = time.perf_counter_ns()
        self._started_cpu_ns = time.process_time_ns()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        wall_ms = max(0.001, (time.perf_counter_ns() - self._started_wall_ns) / 1_000_000.0)
        cpu_ms = max(0.0, (time.process_time_ns() - self._started_cpu_ns) / 1_000_000.0)
        _, peak_heap = tracemalloc.get_traced_memory()
        heap_delta_kb = max(0.0, (peak_heap - self._heap_base) / 1024.0)
        if self._started_tracemalloc:
            tracemalloc.stop()
        rss_after, _ = read_process_rss_mb()
        wal_after = sqlite_total_bytes(*self._db_paths)
        wal_delta = max(0, wal_after - self._wal_before)

        rss_peak = max(
            v for v in (self._rss_before, rss_after) if v is not None
        ) if (self._rss_before is not None or rss_after is not None) else None
        rss_delta = (
            max(0.0, round((rss_after - self._rss_before), 3))
            if (self._rss_before is not None and rss_after is not None)
            else None
        )
        witness_id = "sampler-" + uuid.uuid4().hex[:16]
        self.result = {
            "wall_elapsed_ms": round(wall_ms, 2),
            "embedded_resources": {
                "telemetry_source": "host_process_sampler",
                "source_witness_id": witness_id,
                "cpu_time_ms": round(cpu_ms, 3),
                "rss_baseline_mb": self._rss_before,
                "rss_peak_mb": rss_peak,
                "rss_delta_mb": rss_delta,
                "heap_alloc_peak_kb": round(heap_delta_kb, 2),
                "model_resident_vram_mb": None,
                "ipc_http_bytes": self._ipc_bytes,
                "ledger_wal_bytes": wal_delta,
                "avg_power_mw": None,
                "board_temp_c": None,
            },
        }
