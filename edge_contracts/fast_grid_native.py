"""Pure-stdlib ctypes bridge to optional C++20 `libedge_fast_grid.so` (SDD-080).

Zero third-party dependencies (obeys edge_contracts stdlib-only boundary).
When `libedge_fast_grid.so` is present (e.g. on Jetson Orin NX / Linux Docker),
accelerates 2D obstacle inflation (`clearance_mask`, `_positive_obstacle_free`) by ~200x
and 8-connected ROAM local A* routing by ~50-100x.
When absent or disabled (`EDGE_DISABLE_NATIVE_GRID=1`), returns None so callers
seamlessly fall back to exact pure-Python implementations.
"""
from __future__ import annotations

import array
import ctypes
import os
from pathlib import Path
from typing import Sequence

_LIB: ctypes.CDLL | None = None
_TRIED: bool = False


def _candidate_paths() -> list[str]:
    out: list[str] = []
    env_path = os.environ.get("EDGE_FAST_GRID_LIB", "").strip()
    if env_path:
        out.append(env_path)
    out.extend([
        "/opt/edge/install/lib/libedge_fast_grid.so",
        "/usr/local/lib/libedge_fast_grid.so",
    ])
    here = Path(__file__).resolve().parent.parent
    out.append(str(here / "build" / "libedge_fast_grid.so"))
    return out


def _load_lib() -> ctypes.CDLL | None:
    global _LIB, _TRIED
    if os.environ.get("EDGE_DISABLE_NATIVE_GRID") == "1":
        return None
    if _TRIED:
        return _LIB
    _TRIED = True
    for path in _candidate_paths():
        if not path or not os.path.isfile(path):
            continue
        try:
            lib = ctypes.CDLL(path)
            lib.edge_clearance_mask_u8.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
            ]
            lib.edge_clearance_mask_u8.restype = None

            lib.edge_positive_obstacle_free_u8.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
            ]
            lib.edge_positive_obstacle_free_u8.restype = None

            lib.edge_astar_grid_i32.argtypes = [
                ctypes.c_void_p,  # safe_mask (uint8*)
                ctypes.c_void_p,  # gaps (float*)
                ctypes.c_void_p,  # sem_risk (float*)
                ctypes.c_void_p,  # sem_pref (float*)
                ctypes.c_void_p,  # sem_step (float*)
                ctypes.c_int,     # w
                ctypes.c_int,     # h
                ctypes.c_float,   # res
                ctypes.c_int,     # start_idx
                ctypes.c_int,     # goal_idx
                ctypes.c_float,   # preferred_gap
                ctypes.c_float,   # robot_pref
                ctypes.c_float,   # risk_weight
                ctypes.c_float,   # pref_weight
                ctypes.c_float,   # step_weight
                ctypes.c_int,     # max_nodes
                ctypes.c_void_p,  # out_path (int32*)
                ctypes.c_int,     # out_cap
            ]
            lib.edge_astar_grid_i32.restype = ctypes.c_int
            _LIB = lib
            return _LIB
        except (OSError, AttributeError):
            continue
    return None


def reset_native_loader() -> None:
    """Allow tests to reload native library state after changing env vars."""
    global _LIB, _TRIED
    _LIB = None
    _TRIED = False


def native_available() -> bool:
    return _load_lib() is not None


def _as_i8_buffer(cells: array.array | bytes | bytearray | Sequence[int]) -> bytes:
    if isinstance(cells, bytes):
        return cells
    if isinstance(cells, bytearray):
        return bytes(cells)
    if isinstance(cells, array.array) and cells.typecode == "b":
        return cells.tobytes()
    return array.array("b", cells).tobytes()


def native_clearance_mask(cells: array.array | bytes | Sequence[int], w: int, h: int, pad: int) -> bytearray | None:
    lib = _load_lib()
    if lib is None:
        return None
    raw = _as_i8_buffer(cells)
    if len(raw) != w * h:
        return None
    out = (ctypes.c_uint8 * (w * h))()
    lib.edge_clearance_mask_u8(ctypes.c_char_p(raw), int(w), int(h), int(pad), ctypes.byref(out))
    return bytearray(out)


def native_positive_obstacle_free(cells: array.array | bytes | Sequence[int], w: int, h: int, pad: int) -> bytearray | None:
    lib = _load_lib()
    if lib is None:
        return None
    raw = _as_i8_buffer(cells)
    if len(raw) != w * h:
        return None
    out = (ctypes.c_uint8 * (w * h))()
    lib.edge_positive_obstacle_free_u8(ctypes.c_char_p(raw), int(w), int(h), int(pad), ctypes.byref(out))
    return bytearray(out)


def _as_f32_ptr(seq: Sequence[float] | None) -> tuple[array.array | None, ctypes.c_void_p]:
    if seq is None:
        return None, ctypes.c_void_p(0)
    arr = seq if (isinstance(seq, array.array) and seq.typecode == "f") else array.array("f", seq)
    addr, _ = arr.buffer_info()
    return arr, ctypes.c_void_p(addr)


def native_astar_grid(
    *,
    safe_mask: bytearray | bytes,
    w: int,
    h: int,
    res: float,
    start_idx: int,
    goal_idx: int,
    gaps: Sequence[float] | None = None,
    sem_risk: Sequence[float] | None = None,
    sem_pref: Sequence[float] | None = None,
    sem_step: Sequence[float] | None = None,
    preferred_gap: float = 0.0,
    robot_pref: float = 0.0,
    risk_weight: float = 4.0,
    pref_weight: float = 2.5,
    step_weight: float = 0.0,
    max_nodes: int = 4096,
    out_cap: int = 8192,
) -> tuple[int, list[int]] | None:
    """Run C++20 8-connected ROAM A*; returns `(status_or_len, indices)` or None if native lib unavailable."""
    lib = _load_lib()
    if lib is None:
        return None
    n = w * h
    if len(safe_mask) != n:
        return None
    safe_buf = safe_mask if isinstance(safe_mask, bytes) else bytes(safe_mask)
    _a_g, p_gaps = _as_f32_ptr(gaps)
    _a_r, p_risk = _as_f32_ptr(sem_risk)
    _a_p, p_pref = _as_f32_ptr(sem_pref)
    _a_s, p_step = _as_f32_ptr(sem_step)
    out_arr = array.array("i", [0]) * max(16, int(out_cap))
    out_addr, _ = out_arr.buffer_info()
    rc = lib.edge_astar_grid_i32(
        ctypes.c_char_p(safe_buf),
        p_gaps,
        p_risk,
        p_pref,
        p_step,
        int(w),
        int(h),
        ctypes.c_float(res),
        int(start_idx),
        int(goal_idx),
        ctypes.c_float(preferred_gap),
        ctypes.c_float(robot_pref),
        ctypes.c_float(risk_weight),
        ctypes.c_float(pref_weight),
        ctypes.c_float(step_weight),
        int(max_nodes),
        ctypes.c_void_p(out_addr),
        len(out_arr),
    )
    if rc > 0:
        return rc, list(out_arr[:rc])
    return rc, []
