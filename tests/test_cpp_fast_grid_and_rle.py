"""Unit tests for SDD-080: ctypes C++20 fast grid fallback/parity and SHM RLE local grid consumer."""
from __future__ import annotations

import json
import os
import tempfile
import time
from types import SimpleNamespace
import unittest

from edge_contracts import fast_grid_native, occupancy
from navigation import grid_corridor
from exploration import survey_route
from console.server import cockpit_streams


class CppFastGridAndRleTests(unittest.TestCase):
    def test_ac2_fast_grid_fallback_and_parity_when_native_available(self) -> None:
        w, h, res = 40, 40, 0.10
        cells = [0] * (w * h)
        for x in range(w):
            cells[x] = 100
            cells[(h - 1) * w + x] = 100
        for y in range(h):
            cells[y * w] = 100
            cells[y * w + (w - 1)] = 100
        for y in range(1, h - 1):
            if y < 17 or y > 23:
                cells[y * w + 20] = 100
        grid_dict = {"frame": "odom", "origin": [0.0, 0.0, 0.0], "width": w, "height": h, "resolution": res, "cells": cells}
        g = occupancy.Grid(grid_dict)
        req = {
            "published_grid": grid_dict,
            "live_grid": grid_dict,
            "pose": [0.8, 1.0],
            "goal": [3.2, 3.0],
            "bounds": [0.0, 0.0, 4.0, 4.0],
            "footprint_radius": 0.20,
            "max_step": 0.8,
            "execution_mode": "continuous_path",
            "clearance_margin_m": 0.0,
        }

        old_disable = os.environ.get("EDGE_DISABLE_NATIVE_GRID")
        try:
            os.environ["EDGE_DISABLE_NATIVE_GRID"] = "1"
            fast_grid_native.reset_native_loader()
            self.assertFalse(fast_grid_native.native_available())
            py_safe, pad = occupancy.clearance_mask(g, 0.20)
            py_pos = grid_corridor._positive_obstacle_free(g, 0.20)
            py_route = survey_route.plan_route(req)
            self.assertEqual(py_route["state"], "WAYPOINT")
            self.assertGreaterEqual(len(py_route["through_points"]), 2)

            # Re-enable native discovery (if .so is compiled on Linux/Orin NX, verify bit-for-bit parity)
            os.environ.pop("EDGE_DISABLE_NATIVE_GRID", None)
            fast_grid_native.reset_native_loader()
            if fast_grid_native.native_available():
                cpp_safe, pad2 = occupancy.clearance_mask(g, 0.20)
                cpp_pos = grid_corridor._positive_obstacle_free(g, 0.20)
                cpp_route = survey_route.plan_route(req)
                self.assertEqual(pad, pad2)
                self.assertEqual(py_safe, cpp_safe)
                self.assertEqual(py_pos, cpp_pos)
                self.assertEqual(cpp_route["state"], "WAYPOINT")
        finally:
            if old_disable is None:
                os.environ.pop("EDGE_DISABLE_NATIVE_GRID", None)
            else:
                os.environ["EDGE_DISABLE_NATIVE_GRID"] = old_disable
            fast_grid_native.reset_native_loader()

    def test_ac3_cpp_shm_rle_local_grid_and_avoidance_passthrough(self) -> None:
        old_viz = os.environ.get("EDGE_USE_CPP_VIZ")
        old_allow = os.environ.get("EDGE_ALLOW_LOCAL_VIZ_SHM")
        os.environ["EDGE_USE_CPP_VIZ"] = "1"
        os.environ["EDGE_ALLOW_LOCAL_VIZ_SHM"] = "1"
        try:
            hub = cockpit_streams.CockpitStreamHub(node=None)
            payload = {
                "schema_version": 1,
                "engine": "cpp_O3",
                "proc_ms": 2.4,
                "stationary": True,
                "body_frame": "base_foot",
                "front_fresh": True,
                "rear_fresh": True,
                "rgb_fresh": True,
                "depth_fresh": True,
                "local_grid": {
                    "frame": "odom",
                    "width": 10,
                    "height": 10,
                    "resolution": 0.1,
                    "origin_x": -0.5,
                    "origin_y": -0.5,
                    "origin_yaw": 0.0,
                    "stamp_s": 100.25,
                    "cells_rle": [-1, 20, 0, 75, 100, 5],
                },
                "local_avoidance": {
                    "action": "YIELD_WAIT",
                    "reason": "dynamic_obstacle_yield:dynamic_moving",
                    "nearest_obstacle_m": 1.15,
                    "min_ttc_s": 1.8,
                    "active_count": 2,
                    "dynamic_count": 1,
                    "static_count": 1,
                    "drop_off_detected": False,
                    "tracker_proc_us": 85.2,
                    "persist_to_global_map": False,
                },
            }
            with tempfile.TemporaryDirectory() as td:
                shm_file = os.path.join(td, "edge_perception_viz.json")
                with open(shm_file, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
                ptr = {"schema_version": 1, "transport": "shm", "shm_path": shm_file, "seq": 11}
                hub._on_cpp_viz(SimpleNamespace(data=json.dumps(ptr)))
                lg = hub.latest_cpp_local_grid()
                self.assertIsNotNone(lg)
                _, grid_dict = lg
                self.assertEqual(grid_dict["cells_rle"], [-1, 20, 0, 75, 100, 5])
                summary = hub.summary({"sources": {}})
                self.assertEqual(summary["local_avoidance"]["action"], "YIELD_WAIT")
                self.assertFalse(summary["local_avoidance"]["persist_to_global_map"])

                # Expiry (> 3.5 s) clears BOTH local_grid and local_avoidance cleanly
                hub._cpp_viz_shm_ref = (time.monotonic() - 5.0, shm_file, 11)
                self.assertIsNone(hub.latest_cpp_local_grid())
                self.assertIsNone(hub.summary({"sources": {}})["local_avoidance"])
        finally:
            if old_viz is None:
                os.environ.pop("EDGE_USE_CPP_VIZ", None)
            else:
                os.environ["EDGE_USE_CPP_VIZ"] = old_viz
            if old_allow is None:
                os.environ.pop("EDGE_ALLOW_LOCAL_VIZ_SHM", None)
            else:
                os.environ["EDGE_ALLOW_LOCAL_VIZ_SHM"] = old_allow


if __name__ == "__main__":
    unittest.main()
