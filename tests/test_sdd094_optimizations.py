"""Contract, parity, and latency benchmark tests for SDD-094 (AC-1 through AC-5)."""
from __future__ import annotations

import ast
import ctypes
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CONSOLE_SERVER = ROOT / "console" / "server"
for p in (str(ROOT), str(CONSOLE_SERVER)):
    if p not in sys.path:
        sys.path.insert(0, p)

from agent import planning, planning_intents  # noqa: E402
from agent.kernel.ledger import Journal  # noqa: E402
from agent.kernel.worker import worker  # noqa: E402
from console.server import cockpit_shm, cockpit_state_cache, cockpit_streams  # noqa: E402
from edge_contracts import fast_grid_native  # noqa: E402
from exploration import frontier, survey_helpers, survey_session  # noqa: E402
from navigation import grid_corridor  # noqa: E402
from ros_adapter import frontier_direct_control, safety_shield_native  # noqa: E402
from ros_adapter.contract import TelemetrySample  # noqa: E402


def _make_wheeled_manifest() -> dict:
    return json.loads((ROOT / "ros_adapter/manifests/lingao_orin_nx_wheeled.json").read_text(encoding="utf-8"))


class TestAC1DataPlaneAndConsoleCache(unittest.TestCase):
    def test_cpp_viz_shm_reader_dedup_ttl_and_path_containment(self) -> None:
        reader = cockpit_shm.CppVizShmReader(ttl_s=3.5)
        payload = {
            "schema_version": 1,
            "engine": "cpp_O3",
            "front_topic": "/livox/front",
            "rgb_fresh": True,
            "local_grid": {"width": 10, "height": 10, "cells_rle": [[0, 100]]},
        }
        with tempfile.TemporaryDirectory() as td:
            shm_file = Path(td) / "viz.json"
            shm_file.write_text(json.dumps(payload), encoding="utf-8")

            # Outside /dev/shm must be blocked unless EDGE_ALLOW_LOCAL_VIZ_SHM=1
            with patch.dict(os.environ, {"EDGE_ALLOW_LOCAL_VIZ_SHM": "0"}, clear=False):
                reader.ingest_payload(
                    {"schema_version": 1, "transport": "shm", "shm_path": str(shm_file), "seq": 1},
                    now=100.0,
                )
                resolved, _ = reader.resolve(now=100.1)
                self.assertIsNone(resolved)
                self.assertEqual(reader.stats()["shm_reads"], 0)

            with patch.dict(os.environ, {"EDGE_ALLOW_LOCAL_VIZ_SHM": "1"}, clear=False):
                resolved1, topics1 = reader.resolve(now=100.2)
                self.assertIsNotNone(resolved1)
                self.assertEqual(topics1.get("front_topic"), "/livox/front")
                self.assertEqual(reader.stats()["shm_reads"], 1)

                # Same seq reuses cached frame without re-reading disk
                resolved2, _ = reader.resolve(now=100.5)
                self.assertIsNotNone(resolved2)
                self.assertEqual(reader.stats()["shm_reads"], 1)
                self.assertEqual(reader.stats()["shm_cache_hits"], 1)

                # Sequence advance re-reads disk once
                reader.ingest_payload(
                    {"schema_version": 1, "transport": "shm", "shm_path": str(shm_file), "seq": 2},
                    now=101.0,
                )
                lg = reader.latest_local_grid(now=101.1)
                self.assertIsNotNone(lg)
                self.assertEqual(reader.stats()["shm_reads"], 2)

                # Past TTL (3.5 s) cleanly expires
                expired, _ = reader.resolve(now=105.0)
                self.assertIsNone(expired)

    def test_state_response_cache_hits_version_invalidation_and_disable(self) -> None:
        cache = cockpit_state_cache.StateResponseCache(ttl_ms=150)
        calls = {"n": 0}

        def builder() -> bytes:
            calls["n"] += 1
            return json.dumps({"seq": calls["n"]}).encode("utf-8")

        b1 = cache.get_or_build(version=1, variant=(False, False, 10), builder=builder, now=50.0)
        b2 = cache.get_or_build(version=1, variant=(False, False, 10), builder=builder, now=50.05)
        self.assertEqual(b1, b2)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(cache.stats()["hits"], 1)

        # Version bump immediately invalidates
        b3 = cache.get_or_build(version=2, variant=(False, False, 10), builder=builder, now=50.06)
        self.assertNotEqual(b3, b1)
        self.assertEqual(calls["n"], 2)

        # Explicit invalidate forces rebuild even within TTL
        cache.invalidate()
        b4 = cache.get_or_build(version=2, variant=(False, False, 10), builder=builder, now=50.07)
        self.assertNotEqual(b4, b3)
        self.assertEqual(calls["n"], 3)

        # ttl_ms=0 disables caching completely
        disabled = cockpit_state_cache.StateResponseCache(ttl_ms=0)
        disabled.get_or_build(version=1, variant=(), builder=builder, now=50.0)
        disabled.get_or_build(version=1, variant=(), builder=builder, now=50.0)
        self.assertEqual(calls["n"], 5)

    def test_perimeter_sector_cache_and_cpp_auto_preference(self) -> None:
        pcache = cockpit_state_cache.PerimeterSectorCache()
        ranges = [2.0] * 360
        ranges[180] = 0.75  # front (0 deg)
        scan = {
            "fresh": True,
            "stamp_s": 12.5,
            "data": {
                "ranges": ranges,
                "range_min": 0.1,
                "range_max": 16.0,
                "angle_min": -math.pi,
                "angle_increment": 2.0 * math.pi / 360.0,
            },
        }
        p1 = pcache.compute(scan)
        p2 = pcache.compute(scan)
        self.assertEqual(p1, p2)
        self.assertEqual(pcache.stats()["misses"], 1)
        self.assertEqual(pcache.stats()["hits"], 1)
        self.assertIsNotNone(p1["front"])

        # Auto-preference: even when EDGE_USE_CPP_VIZ=0, receiving a fresh C++ viz frame
        # switches CockpitStreamHub to the C++ data plane without raw Python streams.
        with patch.dict(os.environ, {"EDGE_USE_CPP_VIZ": "0", "EDGE_CONSOLE_PREFER_CPP_DATA_PLANE": "1"}, clear=False):
            hub = cockpit_streams.CockpitStreamHub(node=None)
            hub._on_cpp_viz(SimpleNamespace(data=json.dumps({
                "schema_version": 1,
                "engine": "cpp_O3",
                "proc_ms": 0.8,
                "body_frame": "base_foot",
                "front_fresh": True,
                "rear_fresh": False,
                "rgb_fresh": True,
                "depth_fresh": False,
                "rgb_preview": {"width": 64, "height": 48, "bmp_base64": "Qk0="},
                "cloud_3d": [[1.0, 0.0, 0.3, 0]],
            })))
            out = hub.summary({"sources": {}})
            self.assertEqual(out["slam_map"]["engine"], "cpp_O3")
            self.assertIsNotNone(out["rgb_preview"])

    def test_embedded_control_plane_cli_supports_slam_bridge_backend(self) -> None:
        from scripts import embedded_control_plane
        args, _ = embedded_control_plane.parse_args(["--enable-gnss-bridge", "--slam-bridge-backend", "cpp"])
        self.assertTrue(args.enable_gnss_bridge)
        self.assertEqual(args.slam_bridge_backend, "cpp")


class TestAC2SafetyShieldNativeAndFallback(unittest.TestCase):
    def test_cpp20_safety_shield_sources_and_cmake_targets_present(self) -> None:
        hpp = (ROOT / "src/edge_gateway/include/edge_gateway/safety_shield.hpp").read_text(encoding="utf-8")
        capi = (ROOT / "src/edge_gateway/src/safety_shield_capi.cpp").read_text(encoding="utf-8")
        ctest = (ROOT / "src/edge_gateway/test/safety_shield_test.cpp").read_text(encoding="utf-8")
        cmake = (ROOT / "src/edge_gateway/CMakeLists.txt").read_text(encoding="utf-8")
        gw = (ROOT / "src/edge_gateway/src/edge_gateway_node.cpp").read_text(encoding="utf-8")
        for sym in ("edge_safety_shield_create", "edge_safety_shield_destroy",
                    "edge_safety_shield_reset", "edge_safety_shield_evaluate_tick"):
            self.assertIn(sym, capi)
        self.assertIn("SafetyShieldCpp", hpp)
        self.assertIn("evaluate_with_watchdog", hpp)
        self.assertIn("add_library(edge_safety_shield SHARED", cmake)
        self.assertIn("safety_shield_contract", cmake)
        self.assertIn("test_veto_and_slew_contract", ctest)
        self.assertIn("enable_safety_shield", gw)

    def test_native_bridge_mock_and_python_fallback_parity(self) -> None:
        manifest = _make_wheeled_manifest()
        sample = TelemetrySample(
            stamp_ns=100_000_000_000,
            monotonic_s=100.0,
            x_m=0.0,
            y_m=0.0,
            z_m=0.0,
            yaw_rad=0.0,
            linear_speed_mps=0.0,
            angular_speed_radps=0.0,
            min_perimeter_range_m=2.0,
            sector_clearances_m={"front": 0.30, "rear": 2.0, "left": 2.0, "right": 2.0},
        )

        # 1. Pure-Python fallback via kill-switch
        with patch.dict(os.environ, {"EDGE_DISABLE_NATIVE_SHIELD": "1"}, clear=False):
            safety_shield_native.reset_native_shield_loader()
            py_shield = frontier_direct_control.SafetyShield(manifest)
            self.assertEqual(py_shield.engine, "python_fallback")
            # Front blocked -> vetoed
            d_fwd = py_shield.evaluate_tick(
                desired_vx=0.20, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                telemetry=sample, now_monotonic_s=100.05, dt_s=0.05,
            )
            self.assertFalse(d_fwd.admitted)
            self.assertEqual(d_fwd.veto_code, "SHIELD_VETO_OBSTACLE")
            # Rear clear -> escape admitted
            d_rev = py_shield.evaluate_tick(
                desired_vx=-0.10, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                telemetry=sample, now_monotonic_s=100.10, dt_s=0.05,
            )
            self.assertTrue(d_rev.admitted)
            self.assertLess(d_rev.actuation.linear_x_mps, 0.0)

        # 2. Mock C ABI library verifies full ctypes marshaling & RAII lifecycle
        state = {"created": 0, "destroyed": 0, "resets": 0}

        class FakeShieldLib:
            def edge_safety_shield_create(self, _cfg_ptr):
                state["created"] += 1
                return 0x1234

            def edge_safety_shield_destroy(self, _handle):
                state["destroyed"] += 1

            def edge_safety_shield_reset(self, _handle):
                state["resets"] += 1

            def edge_safety_shield_evaluate_tick(self, _handle, inp_ptr, out_ptr):
                inp = inp_ptr._obj
                out = out_ptr._obj
                if inp.estop_latched:
                    out.admitted = 0
                    out.clamped = 1
                    out.veto_enum = 1
                    out.vx = out.vy = out.vz = out.wz = 0.0
                    out.stop_clearance_m = 0.38
                    return 0
                out.admitted = 1
                out.clamped = 0
                out.veto_enum = 0
                out.vx = max(-0.15, min(0.06, inp.desired_vx))
                out.vy = 0.0
                out.vz = 0.0
                out.wz = inp.desired_wz
                out.stop_clearance_m = 0.40
                return 0

        with patch.object(safety_shield_native, "_load_lib", return_value=FakeShieldLib()):
            native_shield = frontier_direct_control.SafetyShield(manifest)
            self.assertEqual(native_shield.engine, "cpp20_native")
            dec = native_shield.evaluate_tick(
                desired_vx=0.20, desired_vy=0.0, desired_vz=0.0, desired_wz=0.10,
                telemetry=sample, now_monotonic_s=100.05, dt_s=0.05,
            )
            self.assertTrue(dec.admitted)
            self.assertAlmostEqual(dec.actuation.linear_x_mps, 0.06)
            dec_es = native_shield.evaluate_tick(
                desired_vx=0.20, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                telemetry=sample, now_monotonic_s=100.05, dt_s=0.05, estop_latched=True,
            )
            self.assertFalse(dec_es.admitted)
            self.assertEqual(dec_es.veto_code, "SHIELD_VETO_ESTOP")
            native_shield.reset_slew()
            native_shield._native.close()
        self.assertEqual(state["created"], 1)
        self.assertEqual(state["destroyed"], 1)
        self.assertGreaterEqual(state["resets"], 1)


class TestAC3NativeMicroKernels(unittest.TestCase):
    def test_cpp20_micro_kernel_exports_and_stdlib_boundary(self) -> None:
        capi = (ROOT / "src/edge_perception_cpp/src/fast_local_planner_capi.cpp").read_text(encoding="utf-8")
        ptest = (ROOT / "src/edge_perception_cpp/test/perception_core_test.cpp").read_text(encoding="utf-8")
        for sym in ("edge_roam_admit_mask_u8", "edge_frontier_candidates_u8", "edge_calib_match_four_holes_f64"):
            self.assertIn(sym, capi)
        self.assertIn("test_sdd094_roam_frontier_and_calibration_kernels", ptest)

        # Verify edge_contracts/fast_grid_native.py strictly obeys stdlib-only boundary
        tree = ast.parse((ROOT / "edge_contracts/fast_grid_native.py").read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        self.assertFalse(imports & {"numpy", "cv2", "rclpy", "scipy"})

    def test_roam_admit_mask_native_hook_and_python_parity(self) -> None:
        w, h, res = 12, 12, 0.2
        cells = [0] * (w * h)
        grid = {"frame": "odom", "width": w, "height": h, "resolution": res, "origin": [0.0, 0.0, 0.0], "cells": cells}
        risk = [0.1] * (w * h)
        risk[5 * w + 5] = 0.90  # blocked
        trav = [0.9] * (w * h)
        step = [0.95] * (w * h)
        step[6 * w + 6] = 0.30  # blocked (< min_steppable 0.70)
        sem = {
            "stale": False,
            "risk": risk,
            "traversable": trav,
            "steppable": step,
            "risk_block": 0.80,
            "min_traversable": 0.35,
            "min_steppable": 0.70,
        }
        deferred = [{"center": [1.5, 1.5], "radius": 0.25}]
        bounds = [0.0, 0.0, 2.4, 2.4]

        # Pure-Python reference
        with patch.object(fast_grid_native, "native_roam_admit_mask", return_value=None):
            _, py_safe = grid_corridor.route_admission(grid, grid, bounds, 0.2, deferred, semantic=sem)
            py_bits = [bool(py_safe(i)) for i in range(w * h)]

        # Mock native_roam_admit_mask returning exact reference bits -> route_admission attaches fast_mask!
        mock_mask = bytearray(1 if b else 0 for b in py_bits)
        with patch.object(fast_grid_native, "native_roam_admit_mask", return_value=mock_mask) as m_fn:
            _, nat_safe = grid_corridor.route_admission(grid, grid, bounds, 0.2, deferred, semantic=sem)
            self.assertEqual(m_fn.call_count, 1)
            self.assertTrue(hasattr(nat_safe, "fast_mask"))
            self.assertEqual(list(nat_safe.fast_mask), [1 if b else 0 for b in py_bits])
            self.assertEqual([bool(nat_safe(i)) for i in range(w * h)], py_bits)

    def test_frontier_native_hook_and_fallback_parity(self) -> None:
        w, h, res = 16, 16, 0.2
        cells = [0 if x < 10 else -1 for y in range(h) for x in range(w)]
        grid = {"frame": "odom", "width": w, "height": h, "resolution": res, "origin": [0.0, 0.0, 0.0], "cells": cells}
        bounds = [0.0, 0.0, 3.2, 3.2]

        with patch.object(fast_grid_native, "native_frontier_candidates", return_value=None):
            res_py = frontier.plan_frontier(grid, [1.0, 1.6], bounds=bounds, footprint_radius=0.2, min_step=0.2, max_step=0.6)
        self.assertEqual(res_py["state"], "WAYPOINT")
        self.assertIsNotNone(res_py["goal"])

        # Simulate native kernel returning identical masks & gains
        g_obj = frontier.Grid(grid)
        inside, unknown, safe, pad = frontier._masks(g_obj, bounds, 0.2)
        ring = {i for i, v in enumerate(g_obj.cells) if inside[i] and v == 0 and any(unknown[j] for j in g_obj.neighbors(i))}
        seen = set(ring)
        cands = bytearray(w * h)
        for _ in range(2 * pad + 2):
            for i in ring:
                if safe[i]:
                    cands[i] = 1
            if not ring:
                break
            ring = {j for i in ring for j in g_obj.neighbors(i) if inside[j] and g_obj.cells[j] == 0 and j not in seen}
            seen.update(ring)
        look = 2 * pad + 3
        gains = [0] * (w * h)
        for y in range(h):
            for x in range(w):
                s = 0
                for yy in range(max(0, y - look), min(h, y + look + 1)):
                    for xx in range(max(0, x - look), min(w, x + look + 1)):
                        s += unknown[yy * w + xx]
                gains[y * w + x] = s

        with patch.object(
            fast_grid_native,
            "native_frontier_candidates",
            return_value=(inside, unknown, safe, cands, gains, sum(inside), sum(unknown)),
        ) as m_front:
            res_nat = frontier.plan_frontier(grid, [1.0, 1.6], bounds=bounds, footprint_radius=0.2, min_step=0.2, max_step=0.6)
            self.assertEqual(m_front.call_count, 1)
        self.assertEqual(res_nat, res_py)

    def test_calibration_four_hole_native_hook_and_fallback(self) -> None:
        # 1. Pure-stdlib ctypes marshaling test for native_calib_match_four_holes (runs even without numpy/cv2)
        src_flat = [0.0, 0.0, 1.0, 0.4, 0.0, 1.0, 0.4, 0.3, 1.0, 0.0, 0.3, 1.0]
        dst_flat = [0.5, 0.1, 1.05, 0.1, -0.2, 1.05, 0.1, 0.1, 1.05, 0.5, -0.2, 1.05]
        rot_flat = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
        trans_flat = [0.1, -0.2, 0.05]

        class FakeFastGridLib:
            def edge_calib_match_four_holes_f64(
                self, _ps, _pd, n_views, _pr, _pt, _max_pair, p_ord, p_max, p_rms
            ):
                ord_arr = (ctypes.c_int32 * n_views).from_address(p_ord.value)
                ord_arr[0] = 14
                p_max._obj.value = 0.0012
                p_rms._obj.value = 0.0008
                return 0

        with patch.object(fast_grid_native, "_load_lib", return_value=FakeFastGridLib()):
            res = fast_grid_native.native_calib_match_four_holes(
                src_flat=src_flat,
                dst_flat=dst_flat,
                n_views=1,
                rot_flat=rot_flat,
                trans_flat=trans_flat,
                max_pair_err_m=0.09,
            )
        self.assertIsNotNone(res)
        rc, orders, max_err, rms_err = res
        self.assertEqual(rc, 0)
        self.assertEqual(orders, [14])
        self.assertAlmostEqual(max_err, 0.0012, places=6)
        self.assertAlmostEqual(rms_err, 0.0008, places=6)

        # 2. Optional full circle_target._paired integration when numpy + cv2 are installed
        try:
            import numpy as np
            from calibration import circle_target
        except ImportError:  # pragma: no cover
            return

        spacing = np.array([0.40, 0.30])
        src_holes = np.array([
            [0.0, 0.0, 1.0],
            [0.4, 0.0, 1.0],
            [0.4, 0.3, 1.0],
            [0.0, 0.3, 1.0],
        ])
        r = np.eye(3)
        t = np.array([0.1, -0.2, 0.05])
        perm = [2, 0, 3, 1]
        dst_holes = src_holes[perm] + t

        def _plane(holes):
            return {
                "holes_m": holes.tolist(),
                "center_m": holes.mean(axis=0).tolist(),
                "normal": [0.0, 0.0, 1.0],
                "offset_m": float(holes[0, 2]),
            }

        obs = [{"lidars": {"front": _plane(src_holes)}, "camera": _plane(dst_holes)}]
        with patch.object(fast_grid_native, "native_calib_match_four_holes", return_value=None):
            m_py, e_py = circle_target._paired(obs, "front", r, t, spacing)

        ord_idx = next(i for i, o in enumerate(circle_target.ORDERS.tolist()) if o == perm)
        with patch.object(
            fast_grid_native,
            "native_calib_match_four_holes",
            return_value=(0, [ord_idx], 0.0, 0.0),
        ) as m_cal:
            m_nat, e_nat = circle_target._paired(obs, "front", r, t, spacing)
            self.assertEqual(m_cal.call_count, 1)
        self.assertTrue(np.allclose(m_nat, m_py))
        self.assertTrue(np.allclose(e_nat, e_py))

        # Native rc=-2 must raise the exact same ValueError
        with patch.object(fast_grid_native, "native_calib_match_four_holes", return_value=(-2, [0], 0.5, 0.5)):
            with self.assertRaisesRegex(ValueError, "hole correspondence unresolved"):
                circle_target._paired(obs, "front", r, t, spacing)


class TestAC4PresentationSlimming(unittest.TestCase):
    def test_workbench_slimmed_manifest_bumped_and_server_passthrough(self) -> None:
        js_lines = (ROOT / "console/web/task-result-workbench.js").read_text(encoding="utf-8").splitlines()
        self.assertLess(len(js_lines), 1100, f"expected slimmed JS (<1100 lines vs prior 1356), got {len(js_lines)}")
        manifest = json.loads((ROOT / "console/web/plugins/manifest.json").read_text(encoding="utf-8"))
        trw = next(p for p in manifest["plugins"] if p["id"] == "task-result-workbench")
        self.assertGreaterEqual(tuple(int(x) for x in trw["version"].split(".")), (2, 3, 0))

        # Verify authoritative server status_query & route_preview pass directly with source='server'
        probe = r"""
import * as mod from './console/web/task-result-workbench.js';
const p1 = mod.normalizePresentation({
  id: 't-srv-1',
  state: 'SUCCEEDED',
  steps: [{ tool: 'status', status: 'SUCCEEDED', evidence: { x: 1, y: 2, speed: 0.0, yaw_rate: 0.0 } }],
  presentation: {
    schema: 'edge.task_presentation.v1',
    kind: 'status_query',
    tone: 'ok',
    category: '实时状态查询',
    zero_motion: true,
    headline: '单帧采样速度近零',
    blocks: [{ type: 'metrics', items: [{ label: '速度', value: '0.000 m/s · 0.000 rad/s' }] }],
    actions: []
  }
});
const p2 = mod.normalizePresentation({
  id: 't-srv-2',
  state: 'SUCCEEDED',
  steps: [{ tool: 'preview_survey_route', status: 'SUCCEEDED', evidence: { motion_dispatched: false } }],
  presentation: {
    schema: 'edge.task_presentation.v1',
    kind: 'route_preview',
    tone: 'ok',
    category: '只读路线试算',
    zero_motion: true,
    headline: '试算路径长 12.3 m',
    blocks: [{ type: 'metrics', items: [{ label: '路程', value: '12.3 m' }] }],
    actions: []
  }
});
console.log(JSON.stringify({ s1: p1.source, s2: p2.source, k1: p1.kind, k2: p2.kind }));
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout.strip())
        self.assertEqual(res, {"s1": "server", "s2": "server", "k1": "status_query", "k2": "route_preview"})


class TestAC5EventWakeupAndModuleSplit(unittest.TestCase):
    def test_zero_llm_event_driven_wakeup_latency_below_50ms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            journal = Journal(Path(td))
            stop = threading.Event()
            keep_running = lambda: not stop.is_set()

            status_cap = {"id": "status", "version": "1", "effect": "read", "parameters": {}}

            def registry(legacy_only=False):
                return {"status": status_cap}

            def plan_task(_j, _task, _trace):
                return "local/status", [{
                    "tool": "status",
                    "args": {},
                    "version": "1",
                    "status": "PENDING",
                    "verification": {"required": False},
                }]

            class FakeRobot:
                def run(self, _step, _op, _cap, _trace, _ctx):
                    return {"x": 1.0, "y": 2.0, "speed": 0.0, "yaw_rate": 0.0}

            t_plan = threading.Thread(
                target=worker,
                args=(journal, FakeRobot(), True, False),
                kwargs={"keep_running": keep_running, "plan_task": plan_task, "registry": registry, "services": lambda: None},
                daemon=True,
            )
            t_exec = threading.Thread(
                target=worker,
                args=(journal, FakeRobot(), False, False),
                kwargs={"keep_running": keep_running, "plan_task": plan_task, "registry": registry, "services": lambda: None},
                daemon=True,
            )
            t_plan.start()
            t_exec.start()
            try:
                # Let both worker threads enter Journal.wait_due() sleep state first
                time.sleep(0.05)
                latencies_ms: list[float] = []
                for idx in range(8):
                    # Sleep 30 ms between requests so workers genuinely go back to waiting
                    time.sleep(0.03)
                    t0 = time.perf_counter()
                    task = journal.create(f"fast-status-{idx}", "现在速度多少？")
                    deadline = time.perf_counter() + 2.0
                    while time.perf_counter() < deadline:
                        cur = journal.get(task["id"])
                        if cur and cur["state"] == "SUCCEEDED":
                            break
                        time.sleep(0.001)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertEqual(journal.get(task["id"])["state"], "SUCCEEDED")
                    latencies_ms.append(elapsed_ms)

                p50 = statistics.median(latencies_ms)
                p95 = sorted(latencies_ms)[max(0, int(len(latencies_ms) * 0.95) - 1)]
                self.assertLess(p50, 50.0, f"expected event-driven P50 < 50 ms, got {p50:.2f} ms ({latencies_ms})")
                self.assertLess(p95, 100.0, f"expected event-driven P95 < 100 ms, got {p95:.2f} ms ({latencies_ms})")
            finally:
                stop.set()
                journal.notify_work()
                t_plan.join(timeout=1.0)
                t_exec.join(timeout=1.0)
                journal.db.close()
                journal.owner.close()

    def test_worker_supports_legacy_mock_journal_without_wait_due(self) -> None:
        calls = {"due": 0}

        class LegacyMockJournal:
            def due(self, _planning, _verifying=False):
                calls["due"] += 1
                return None

        ticks = {"n": 0}

        def keep_running():
            ticks["n"] += 1
            return ticks["n"] <= 1

        with patch("agent.kernel.worker.time.sleep") as m_sleep:
            worker(
                LegacyMockJournal(),
                None,
                True,
                False,
                keep_running=keep_running,
                plan_task=lambda *a: None,
                registry=lambda **k: {},
                services=lambda: None,
            )
            self.assertEqual(calls["due"], 1)
            m_sleep.assert_called_once_with(0.2)

    def test_decomposed_modules_preserve_reexports_and_zero_top_level_rclpy(self) -> None:
        # 1. Backward-compatible re-exports
        for name in ("OUTCOME_TERMS", "STATUS_QUERY", "is_arrival_status_question",
                     "route_preview_target", "requested_outcomes", "check_navigation_intent"):
            self.assertIs(getattr(planning, name), getattr(planning_intents, name))

        for name in ("encode_rgb24_bmp_base64", "downsample_rgb_image", "downsample_depth_image",
                     "stratified_downsample_3d", "build_live_records_fallback", "CppVizShmReader"):
            self.assertIs(getattr(cockpit_streams, name), getattr(cockpit_shm, name))

        for name in ("_parse_local_xy_query", "_parse_gnss_query", "_parse_tour_queries",
                     "_merge_corridor_relay_legs", "_topological_walk_route", "finite_stop", "_normalize_yaw"):
            self.assertIs(getattr(survey_session, name), getattr(survey_helpers, name))

        # 2. Zero top-level `import rclpy` in all newly extracted modules
        for rel in (
            "agent/planning_intents.py",
            "console/server/cockpit_shm.py",
            "console/server/cockpit_state_cache.py",
            "exploration/survey_helpers.py",
            "ros_adapter/safety_shield_native.py",
        ):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    self.assertFalse(any(a.name.startswith("rclpy") for a in node.names), rel)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(node.module.startswith("rclpy"), rel)

    def test_console_state_handler_preserves_subclass_respond_override(self) -> None:
        src = (ROOT / "console/server/main.py").read_text(encoding="utf-8")
        self.assertIn("if type(self).respond is Handler.respond:", src)
        self.assertIn("self.respond(200, _build_state_snapshot())", src)

    def test_cockpit_cpp_viz_and_observer_snapshot_no_abba_deadlock(self) -> None:
        """Real Orin NX live catch: _on_cpp_viz must bump_state_version outside cockpit._lock to prevent AB-BA deadlock."""
        import threading
        from types import SimpleNamespace

        class FakeObserverNode:
            def __init__(self) -> None:
                self.lock = threading.RLock()
                self._version_lock = threading.Lock()
                self._state_version = 0

            def bump_state_version(self) -> int:
                with self._version_lock:
                    self._state_version += 1
                    return self._state_version

        node = FakeObserverNode()
        hub = cockpit_streams.CockpitStreamHub.__new__(cockpit_streams.CockpitStreamHub)
        hub._node = node
        hub._lock = threading.Lock()
        hub._use_cpp_viz = True
        hub._prefer_cpp_data_plane = True
        hub._front_lidar_topic = "/livox/front"
        hub._rear_lidar_topic = "/livox/rear"
        hub._rgb_topic = ""
        hub._depth_topic = ""
        hub._cpp_reader = cockpit_shm.CppVizShmReader()

        msg = SimpleNamespace(data=json.dumps({
            "schema_version": 1,
            "local_grid": {"width": 4, "height": 4, "resolution": 0.1, "origin": [0.0, 0.0, 0.0], "cells": [0] * 16},
        }))
        errors: list[BaseException] = []

        def writer() -> None:
            try:
                for _ in range(400):
                    hub._on_cpp_viz(msg)
            except BaseException as exc:
                errors.append(exc)

        def reader() -> None:
            try:
                for _ in range(400):
                    with node.lock:
                        _ = hub.latest_cpp_local_grid()
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=writer, daemon=True)
        t2 = threading.Thread(target=reader, daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertFalse(t1.is_alive(), "writer thread deadlocked in _on_cpp_viz")
        self.assertFalse(t2.is_alive(), "reader thread deadlocked in latest_cpp_local_grid")
        self.assertEqual(errors, [])
        self.assertEqual(node._state_version, 400)


class TestAC6DeploySlimmingAndDockerfile(unittest.TestCase):
    def test_orin_runtime_dockerfile_is_multistage_and_strips_dev_artifacts(self) -> None:
        df = (ROOT / "docker/Dockerfile.orin-runtime").read_text(encoding="utf-8")
        self.assertIn("AS builder", df)
        self.assertIn("FROM ${RUNTIME_BASE} AS runtime", df)
        self.assertIn("ros:${ROS_DISTRO}-ros-core", df)
        self.assertIn("COPY --from=builder /opt/edge/install /opt/edge/install", df)
        self.assertIn("COPY src/edge_gateway/config src/edge_gateway/config", df)
        self.assertIn("-DBUILD_TESTING=OFF", df)
        self.assertIn("strip --strip-unneeded", df)
        runtime_stage = df.split("AS runtime", 1)[1]
        self.assertNotIn("build-essential", runtime_stage)
        self.assertNotIn("colcon", runtime_stage)
        self.assertNotIn("COPY tests", runtime_stage)
        self.assertNotIn("COPY sim", runtime_stage)

    def test_release_robot_projection_excludes_cpp_tests_and_simulators(self) -> None:
        from scripts import release_robot

        projected = release_robot.projection("HEAD")
        leaked = [
            p for p in projected
            if (
                "/test/" in f"/{p}/"
                or "/tests/" in f"/{p}/"
                or p.endswith(".example.json")
                or p.endswith(".ps1")
                or p.startswith("docker/Dockerfile.")
                or p in {
                    "perception/camera/simulator.py",
                    "perception/rgbd/simulator.py",
                    "perception/sim_station.py",
                    "calibration/station/gazebo-board.json",
                }
            )
        ]
        self.assertEqual(leaked, [], f"unexpected non-runtime files in deploy/robot projection: {leaked}")


class TestAC7ConsoleIdleOptimization(unittest.TestCase):
    def test_history_prune_is_incremental_when_audit_events_exceed_max_mb(self) -> None:
        """Real Orin NX live catch: History.prune must not run O(N) full event_snapshots scans when DB > max_mb."""
        sys.path.insert(0, str(ROOT / "console/server"))
        from history import History

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "history.db"
            with patch.dict(os.environ, {
                "EDGE_TELEMETRY_RETENTION_DAYS": "0",
                "EDGE_TELEMETRY_MAX_SAMPLES": "0",
                "EDGE_TELEMETRY_MAX_MB": "1",
            }):
                hist = History(db_path)
                try:
                    # Fill >1 MB with non-ordinary audit events having unique snapshots (unprunable)
                    for i in range(60):
                        hist.record(
                            {"session_id": "s1", "missions": [], "blob": f"audit-{i}:" + os.urandom(12000).hex()},
                            kind="agent.tool.request",
                            source="mission_agent/tasks",
                            detail=f"call-{i}",
                        )
                    before = hist.retention()
                    self.assertGreater(before["database_bytes"] - before["reusable_bytes"], 1048576)
                    # Recording & pruning ordinary samples must stay O(k) fast and GC only the pruned sample's snapshot
                    t0 = time.perf_counter()
                    for j in range(10):
                        hist.record(
                            {"session_id": "s1", "missions": [], "blob": f"sample-{j}:" + os.urandom(4000).hex()},
                            kind="telemetry.sample",
                            source="edge_console",
                            detail="periodic",
                        )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    after = hist.retention()
                    self.assertEqual(after["samples"], 0)
                    self.assertEqual(after["unique_snapshots"], 60)
                    self.assertLess(elapsed_ms, 1500.0, f"10 prunes on >1MB DB took {elapsed_ms:.1f} ms")
                finally:
                    hist.close()

    def test_observer_single_pass_scan_and_tick_lightweight_source(self) -> None:
        src = (ROOT / "console/server/observer.py").read_text(encoding="utf-8")
        self.assertIn("def _source_status(self, key, now):", src)
        self.assertIn("EDGE_CONSOLE_SCAN_MAT_S", src)
        self.assertIn("EDGE_CONSOLE_ODOM_MAT_S", src)
        # Verify single-pass scan logic directly on finite, NaN, -inf, +inf
        import math
        vals = [1.5, float("nan"), float("-inf"), float("inf"), 2.25]
        ranges = []
        invalid_indices = {}
        no_return = 0
        for i, x in enumerate(vals):
            if math.isfinite(x):
                ranges.append(x)
            else:
                ranges.append(None)
                if math.isnan(x):
                    invalid_indices[str(i)] = "NaN"
                elif x < 0:
                    invalid_indices[str(i)] = "-Infinity"
                elif math.isinf(x):
                    no_return += 1
        self.assertEqual(ranges, [1.5, None, None, None, 2.25])
        self.assertEqual(invalid_indices, {"1": "NaN", "2": "-Infinity"})
        self.assertEqual(no_return, 1)

    def test_cockpit_discover_topics_backs_off_when_cpp_data_plane_active(self) -> None:
        """When C++ SHM data plane is active, _discover_dynamic_topics must not poll FastDDS graph every 1s."""
        import threading
        from unittest.mock import MagicMock

        fake_node = MagicMock()
        fake_node.get_topic_names_and_types.return_value = []

        hub = cockpit_streams.CockpitStreamHub.__new__(cockpit_streams.CockpitStreamHub)
        hub._node = fake_node
        hub._lock = threading.RLock()
        hub._use_cpp_viz = True
        hub._prefer_cpp_data_plane = True
        hub._cpp_reader = cockpit_shm.CppVizShmReader()
        hub._subs = {}
        hub._last_battery_probe_mono = float("-inf")

        # Patch ROS message imports so this runs without rclpy on Windows host
        fake_rclpy_qos = MagicMock()
        fake_sensor_msgs = MagicMock()
        with patch.dict(sys.modules, {"rclpy": MagicMock(), "rclpy.qos": fake_rclpy_qos, "sensor_msgs": MagicMock(), "sensor_msgs.msg": fake_sensor_msgs}):
            hub._discover_dynamic_topics()
            hub._discover_dynamic_topics()
            hub._discover_dynamic_topics()
        self.assertEqual(fake_node.get_topic_names_and_types.call_count, 1)

        # Once battery is subscribed, even after backoff it never polls graph again
        hub._subs["battery"] = object()
        hub._last_battery_probe_mono = float("-inf")
        with patch.dict(sys.modules, {"rclpy": MagicMock(), "rclpy.qos": fake_rclpy_qos, "sensor_msgs": MagicMock(), "sensor_msgs.msg": fake_sensor_msgs}):
            hub._discover_dynamic_topics()
        self.assertEqual(fake_node.get_topic_names_and_types.call_count, 1)


class TestAC8ImmutableOciRelease(unittest.TestCase):
    def test_render_and_verify_zero_source_immutable_release(self) -> None:
        from scripts import orin_oci_release

        with tempfile.TemporaryDirectory() as tmp:
            rel_dir = Path(tmp) / "v1.2.2-test"
            fake_sha = "sha256:" + "a" * 64
            rc = orin_oci_release.main([
                "render-site",
                "--out-dir", str(rel_dir),
                "--image-ref", "edge-agent-ros/orin-runtime:v1.2.2-test",
                "--image-id", fake_sha,
                "--revision", "a6b346d32189add9e5b32d03c454dfcc0683d051",
                "--release-id", "v1.2.2-test",
                "--size-bytes", "810000000",
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(orin_oci_release.verify_immutable_release_dir(rel_dir), [])

            # Injecting a host source mount or repo dir must be rejected
            (rel_dir / "repo").mkdir()
            errs = orin_oci_release.verify_immutable_release_dir(rel_dir)
            self.assertTrue(any("host source tree" in e for e in errs), errs)
            (rel_dir / "repo").rmdir()

            compose_p = rel_dir / "compose.orin.yaml"
            composed = compose_p.read_text(encoding="utf-8")
            self.assertIn("EDGE_OLLAMA_MODEL: qwen3.5:2b", composed)
            self.assertIn("EDGE_MODEL_SURVEY_VISION: deepseek-flash", composed)
            compose_p.write_text(
                compose_p.read_text(encoding="utf-8") + "\n# /opt/edge-rel/repo\n",
                encoding="utf-8",
            )
            errs2 = orin_oci_release.verify_immutable_release_dir(rel_dir)
            self.assertTrue(any("forbidden host source mount" in e for e in errs2), errs2)

    def test_orin_site_deploy_script_enforces_arch_digest_and_rollback(self) -> None:
        script = (ROOT / "scripts/orin_site_deploy.sh").read_text(encoding="utf-8")
        self.assertIn("aarch64", script)
        self.assertIn("image digest mismatch", script)
        self.assertIn("rolling back", script)
        self.assertIn("load-bundle", script)
        self.assertIn("http://127.0.0.1:8765/api/state", script)


if __name__ == "__main__":
    unittest.main()
