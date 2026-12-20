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

            # SDD-094 optional micro-kernel symbols (backward compatible with older .so builds)
            roam_fn = getattr(lib, "edge_roam_admit_mask_u8", None)
            if roam_fn is not None:
                roam_fn.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_int, ctypes.c_int,
                    ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                    ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                    ctypes.c_double,
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_float, ctypes.c_float, ctypes.c_float,
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_void_p,
                ]
                roam_fn.restype = None

            front_fn = getattr(lib, "edge_frontier_candidates_u8", None)
            if front_fn is not None:
                front_fn.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                    ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                    ctypes.c_double,
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_void_p, ctypes.c_void_p,
                ]
                front_fn.restype = None

            calib_fn = getattr(lib, "edge_calib_match_four_holes_f64", None)
            if calib_fn is not None:
                calib_fn.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_double,
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                ]
                calib_fn.restype = ctypes.c_int32

            match_fn = getattr(lib, "edge_structural_match_f64_v1", None)
            if match_fn is not None:
                match_fn.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_double, ctypes.c_double, ctypes.c_double,
                    ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                    ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_void_p,
                ]
                match_fn.restype = ctypes.c_int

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


def _as_f64_ptr(seq: Sequence[float] | None) -> tuple[array.array | None, ctypes.c_void_p]:
    if seq is None:
        return None, ctypes.c_void_p(0)
    arr = seq if (isinstance(seq, array.array) and seq.typecode == "d") else array.array("d", seq)
    addr, _ = arr.buffer_info()
    return arr, ctypes.c_void_p(addr)


def structural_match_available() -> bool:
    return getattr(_load_lib(), "edge_structural_match_f64_v1", None) is not None


def native_structural_match(
    field: array.array, free: bytes, w: int, h: int, pad: int,
    resolution: float, ox: float, oy: float,
    points: Sequence[tuple[float, float]], centers: Sequence[tuple[float, float]],
    yaws: Sequence[float], radius: float, step: float,
) -> tuple[float, float, float, float] | None:
    """SDD-150. Return best XY-yaw and the refined rival score, never admission."""
    fn = getattr(_load_lib(), "edge_structural_match_f64_v1", None)
    if (fn is None or not isinstance(field, array.array) or field.typecode != "d"
            or not isinstance(free, bytes) or not (0 < w * h <= 100_000_000 and w > 0)
            or len(field) != w * h or len(free) != w * h
            or not (1 <= len(points) <= 128 and 1 <= len(centers) <= 64 and 1 <= len(yaws) <= 40)):
        return None
    scans = array.array("d", (v for x, y in points for v in (x, y)))
    seeds = array.array("d", (v for x, y in centers for v in (x, y)))
    angles = array.array("d", yaws)
    result = (ctypes.c_double * 4)()
    # Hold exported buffers until the native call returns, even while ctypes releases the GIL.
    rc = fn(
        ctypes.byref(ctypes.c_double.from_buffer(field)), ctypes.c_char_p(free), w, h, pad,
        resolution, ox, oy, scans.buffer_info()[0], len(scans) // 2,
        seeds.buffer_info()[0], len(seeds) // 2, angles.buffer_info()[0], len(angles),
        radius, step, ctypes.byref(result),
    )
    return None if rc else (result[0], result[1], result[2], result[3])


def native_roam_admit_mask(
    *,
    clear_mask: bytearray | bytes,
    live_mask: bytearray | bytes,
    w: int,
    h: int,
    resolution: float,
    ox: float,
    oy: float,
    yaw: float,
    bounds: Sequence[float],
    radius: float,
    sem_risk: Sequence[float] | None = None,
    sem_traversable: Sequence[float] | None = None,
    sem_steppable: Sequence[float] | None = None,
    sem_active: bool = False,
    risk_block: float = 0.80,
    min_traversable: float = 0.35,
    min_steppable: float = 0.0,
    deferred: Sequence[dict] = (),
) -> bytearray | None:
    """Compute combined ROAM 4-channel + ROI bounds + keepout admission mask in C++20 (SDD-094)."""
    lib = _load_lib()
    fn = getattr(lib, "edge_roam_admit_mask_u8", None) if lib is not None else None
    if fn is None:
        return None
    n = int(w) * int(h)
    if len(clear_mask) != n or len(live_mask) != n or len(bounds) < 4:
        return None
    clear_b = clear_mask if isinstance(clear_mask, bytes) else bytes(clear_mask)
    live_b = live_mask if isinstance(live_mask, bytes) else bytes(live_mask)
    _ar, p_risk = _as_f32_ptr(sem_risk if sem_active else None)
    _at, p_trav = _as_f32_ptr(sem_traversable if sem_active else None)
    _as, p_step = _as_f32_ptr(sem_steppable if sem_active else None)
    if deferred:
        dcx = [float(r["center"][0]) for r in deferred]
        dcy = [float(r["center"][1]) for r in deferred]
        dr = [float(r["radius"]) for r in deferred]
        _ax, p_dcx = _as_f64_ptr(dcx)
        _ay, p_dcy = _as_f64_ptr(dcy)
        _ad, p_dr = _as_f64_ptr(dr)
        ndef = len(dcx)
    else:
        _ax = _ay = _ad = None
        p_dcx = p_dcy = p_dr = ctypes.c_void_p(0)
        ndef = 0
    out = (ctypes.c_uint8 * n)()
    fn(
        ctypes.c_char_p(clear_b),
        ctypes.c_char_p(live_b),
        int(w),
        int(h),
        ctypes.c_double(resolution),
        ctypes.c_double(ox),
        ctypes.c_double(oy),
        ctypes.c_double(yaw),
        ctypes.c_double(bounds[0]),
        ctypes.c_double(bounds[1]),
        ctypes.c_double(bounds[2]),
        ctypes.c_double(bounds[3]),
        ctypes.c_double(radius),
        p_risk,
        p_trav,
        p_step,
        1 if sem_active else 0,
        ctypes.c_float(risk_block),
        ctypes.c_float(min_traversable),
        ctypes.c_float(min_steppable),
        p_dcx,
        p_dcy,
        p_dr,
        int(ndef),
        ctypes.byref(out),
    )
    return bytearray(out)


def native_frontier_candidates(
    *,
    cells: array.array | bytes | Sequence[int],
    safe_mask: bytearray | bytes,
    w: int,
    h: int,
    pad: int,
    resolution: float,
    ox: float,
    oy: float,
    yaw: float,
    bounds: Sequence[float],
    radius: float,
) -> tuple[bytearray, bytearray, bytearray, bytearray, array.array, int, int] | None:
    """Compute ROI masks, multi-ring frontier candidates, and 2D prefix-sum gains in C++20 (SDD-094)."""
    lib = _load_lib()
    fn = getattr(lib, "edge_frontier_candidates_u8", None) if lib is not None else None
    if fn is None:
        return None
    n = int(w) * int(h)
    raw = _as_i8_buffer(cells)
    if len(raw) != n or len(safe_mask) != n or len(bounds) < 4:
        return None
    safe_b = safe_mask if isinstance(safe_mask, bytes) else bytes(safe_mask)
    out_inside = (ctypes.c_uint8 * n)()
    out_unknown = (ctypes.c_uint8 * n)()
    out_safe_roi = (ctypes.c_uint8 * n)()
    out_cands = (ctypes.c_uint8 * n)()
    gains = array.array("i", [0]) * n
    g_addr, _ = gains.buffer_info()
    counts = (ctypes.c_int32 * 2)()
    fn(
        ctypes.c_char_p(raw),
        ctypes.c_char_p(safe_b),
        int(w),
        int(h),
        int(pad),
        ctypes.c_double(resolution),
        ctypes.c_double(ox),
        ctypes.c_double(oy),
        ctypes.c_double(yaw),
        ctypes.c_double(bounds[0]),
        ctypes.c_double(bounds[1]),
        ctypes.c_double(bounds[2]),
        ctypes.c_double(bounds[3]),
        ctypes.c_double(radius),
        ctypes.byref(out_inside),
        ctypes.byref(out_unknown),
        ctypes.byref(out_safe_roi),
        ctypes.byref(out_cands),
        ctypes.c_void_p(g_addr),
        ctypes.byref(counts),
    )
    return (
        bytearray(out_inside),
        bytearray(out_unknown),
        bytearray(out_safe_roi),
        bytearray(out_cands),
        gains,
        int(counts[0]),
        int(counts[1]),
    )


def native_calib_match_four_holes(
    *,
    src_flat: Sequence[float],
    dst_flat: Sequence[float],
    n_views: int,
    rot_flat: Sequence[float],
    trans_flat: Sequence[float],
    max_pair_err_m: float,
) -> tuple[int, list[int], float, float] | None:
    """Match 4-hole correspondences across N calibration views in C++20 (SDD-094).

    Returns `(rc, order_indices, max_err_m, rms_err_m)` or None when native lib is unavailable.
    `rc == 0` indicates all views matched within `max_pair_err_m`; `rc == -2` indicates unresolved.
    """
    lib = _load_lib()
    fn = getattr(lib, "edge_calib_match_four_holes_f64", None) if lib is not None else None
    if fn is None:
        return None
    if n_views <= 0 or len(src_flat) != n_views * 12 or len(dst_flat) != n_views * 12:
        return None
    if len(rot_flat) != 9 or len(trans_flat) != 3:
        return None
    _asrc, p_src = _as_f64_ptr(src_flat)
    _adst, p_dst = _as_f64_ptr(dst_flat)
    _arot, p_rot = _as_f64_ptr(rot_flat)
    _atr, p_tr = _as_f64_ptr(trans_flat)
    orders = array.array("i", [0]) * int(n_views)
    ord_addr, _ = orders.buffer_info()
    max_err = ctypes.c_double(0.0)
    rms_err = ctypes.c_double(0.0)
    rc = int(fn(
        p_src,
        p_dst,
        int(n_views),
        p_rot,
        p_tr,
        ctypes.c_double(max_pair_err_m),
        ctypes.c_void_p(ord_addr),
        ctypes.byref(max_err),
        ctypes.byref(rms_err),
    ))
    return rc, list(orders), float(max_err.value), float(rms_err.value)
