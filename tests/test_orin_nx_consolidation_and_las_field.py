"""Unit and contract tests for SDD-077: Orin NX 2-container consolidation, binary grid transport, and LAS field importer."""
from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

from edge_contracts.gnss_relocalization import StructuralScanMatcher, plan_relocalization_bootstrap_vector
from edge_contracts.occupancy import (
    Grid,
    SharedGridRing,
    clamp_negative_cells_to_free,
    grid_cells_bytes,
    grid_cells_view,
    materialize_grid_cells_list,
    pack_grid_wire,
    pack_payload_grids_wire,
    sanitize_checkpoint_rows,
)
from edge_contracts.service_directory import PluginUnavailable
from exploration.survey_providers import MapStore, build_provider_endpoints
from exploration.survey_route import route as plan_survey_route
from exploration.survey_session import (
    LOAD,
    ROUTE,
    Survey,
    clear_inprocess_endpoints,
    register_inprocess_endpoints,
)
from perception.las_field_importer import (
    RealLasFieldTwinData,
    compile_las_field_map,
    inspect_las_header,
    transverse_mercator_to_wgs84,
)

ROOT = Path(__file__).resolve().parents[1]


def _write_synthetic_las(path: Path, points_xyz: list[tuple[float, float, float]]) -> None:
    """Write a minimal valid ASPRS LAS 1.2 Format 3 file with Transverse Mercator GeoTIFF VLRs."""
    ox, oy, oz = 554844.0, 3312825.0, 15.0
    sx = sy = sz = 0.001
    xs = [p[0] for p in points_xyz]
    ys = [p[1] for p in points_xyz]
    zs = [p[2] for p in points_xyz]

    # GeoTIFF VLR 34736 (doubles: central_meridian=120.0, false_easting=500000.0, false_northing=0.0, k0=1.0)
    vlr_doubles = struct.pack("<4d", 120.0, 500000.0, 0.0, 1.0)
    vlr1 = struct.pack("<H16sHH32s", 0, b"LASF_Projection\x00", 34736, len(vlr_doubles), b"GeoDoubleParams\x00" + b"\x00" * 16) + vlr_doubles

    # GeoTIFF VLR 34735 (GeoKeyDirectoryTag pointing 3080->0, 3082->1, 3083->2, 3092->3)
    geokeys = struct.pack(
        "<20H",
        1, 1, 0, 4,
        3080, 34736, 1, 0,
        3082, 34736, 1, 1,
        3083, 34736, 1, 2,
        3092, 34736, 1, 3,
    )
    vlr2 = struct.pack("<H16sHH32s", 0, b"LASF_Projection\x00", 34735, len(geokeys), b"GeoKeyDirectory\x00" + b"\x00" * 16) + geokeys

    hdr_size = 227
    off_pts = hdr_size + len(vlr1) + len(vlr2)
    pt_len = 34
    n_pts = len(points_xyz)

    hdr = bytearray(hdr_size)
    hdr[0:4] = b"LASF"
    hdr[24] = 1
    hdr[25] = 2
    struct.pack_into("<H", hdr, 94, hdr_size)
    struct.pack_into("<I", hdr, 96, off_pts)
    struct.pack_into("<I", hdr, 100, 2)
    hdr[104] = 3
    struct.pack_into("<H", hdr, 105, pt_len)
    struct.pack_into("<I", hdr, 107, n_pts)
    struct.pack_into("<I", hdr, 111, n_pts)
    struct.pack_into("<3d", hdr, 131, sx, sy, sz)
    struct.pack_into("<3d", hdr, 155, ox, oy, oz)
    struct.pack_into("<6d", hdr, 179, max(xs), min(xs), max(ys), min(ys), max(zs), min(zs))

    rec_buf = bytearray(n_pts * pt_len)
    for i, (px, py, pz) in enumerate(points_xyz):
        xi = int(round((px - ox) / sx))
        yi = int(round((py - oy) / sy))
        zi = int(round((pz - oz) / sz))
        struct.pack_into("<iii", rec_buf, i * pt_len, xi, yi, zi)

    path.write_bytes(bytes(hdr) + vlr1 + vlr2 + bytes(rec_buf))


class TestOrinNxConsolidationAndLasField(unittest.TestCase):
    def tearDown(self) -> None:
        clear_inprocess_endpoints()

    def test_binary_and_shm_grid_zero_large_json_arrays(self) -> None:
        w, h = 240, 240
        cells = [-1 if (x + y) % 11 == 0 else (100 if x in (0, w - 1) or y in (0, h - 1) else 0)
                 for y in range(h) for x in range(w)]
        legacy = {"frame": "odom", "origin": [-12.0, -12.0, 0.0], "width": w, "height": h, "resolution": 0.1, "cells": cells}
        g = Grid(legacy)
        self.assertEqual(g.cells.typecode, "b")
        self.assertEqual(g.cells.itemsize, 1)
        self.assertEqual(len(g.cells), w * h)

        with tempfile.TemporaryDirectory() as td:
            ring = SharedGridRing(shm_dir=Path(td), prefix="test_shm")
            try:
                raw_bytes = grid_cells_bytes(legacy)
                desc = ring.write(raw_bytes)
                self.assertIsNotNone(desc)
            finally:
                ring.close()

            wire = pack_grid_wire({"frame": "odom", "origin": [-12.0, -12.0, 0.0], "width": w, "height": h,
                                   "resolution": 0.1, "cells_bin": raw_bytes}, use_shm=False)
            self.assertNotIn("cells", wire)
            self.assertNotIn("cells_bin", wire)
            self.assertIn("cells_b64", wire)

            legacy_json = json.dumps(legacy)
            wire_json = json.dumps(wire)
            self.assertLess(len(wire_json), int(len(legacy_json) * 0.45))

            g2 = Grid(wire)
            self.assertEqual(g2.cells, g.cells)

            clamped = clamp_negative_cells_to_free(wire)
            self.assertTrue(all(v >= 0 for v in grid_cells_view(clamped)))

            # Explicit `cells` override on copied binary dict must win over stale `cells_b64`
            overridden = {**wire, "cells": [0] * (w * h)}
            self.assertTrue(all(v == 0 for v in Grid(overridden).cells))

            # Checkpoint sanitization converts `cells_bin` bytes to JSON-serializable `cells_b64`
            sanitized = sanitize_checkpoint_rows({"t1": {"grid": clamped}})
            dumped = json.loads(json.dumps(sanitized))
            self.assertEqual(len(Grid(dumped["t1"]["grid"]).cells), w * h)
            materialized = materialize_grid_cells_list(dumped["t1"]["grid"])
            self.assertIsInstance(materialized["cells"], list)

    def test_route_and_scan_matcher_accept_binary_grids_directly(self) -> None:
        w, h = 40, 40
        cells = [0] * (w * h)
        for x in range(w):
            cells[0 * w + x] = 100
            cells[(h - 1) * w + x] = 100
        bin_grid = {
            "frame": "odom",
            "origin": [-2.0, -2.0, 0.0],
            "width": w,
            "height": h,
            "resolution": 0.10,
            "cells_bin": grid_cells_bytes({"cells": cells}),
        }
        plan = plan_survey_route({
            "published_grid": bin_grid,
            "live_grid": bin_grid,
            "pose": [0.0, 0.0],
            "goal": [1.0, 0.0],
            "bounds": [-2.0, -2.0, 2.0, 2.0],
            "footprint_radius": 0.25,
            "max_step": 1.2,
            "execution_mode": "continuous_path",
            "observed_prefix": True,
        })
        self.assertEqual(plan["state"], "WAYPOINT")

        matcher = StructuralScanMatcher({**bin_grid, "frame": "map"})
        self.assertEqual(matcher.obstacle_count, 2 * w)
        boot = plan_relocalization_bootstrap_vector(
            grid_dict=bin_grid, scan_ranges=[4.0] * 180, odom_x=0.0, odom_y=0.0, odom_yaw=0.0,
            footprint_radius_m=0.25, safety_margin_m=0.20, bootstrap_dist_m=0.80,
        )
        self.assertIsNotNone(boot)

    def test_inprocess_provider_dispatch_preserves_draining_and_binding_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reg_dir = root / "runtime"
            reg_dir.mkdir()
            maps_dir = root / "maps"
            endpoints = build_provider_endpoints(maps_dir, role="all")
            base_url = "http://127.0.0.1:19999"  # Unbound TCP port proves zero socket traffic!

            manifest = {
                "schema_version": 1,
                "id": "test-route",
                "version": "1.0.0",
                "endpoint": f"{base_url}/route",
                "provides": [ROUTE],
                "requires": [],
            }
            manifest_path = reg_dir / "test-route.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            register_inprocess_endpoints(base_url, endpoints, directory=reg_dir)

            class _DummyRover:
                pass

            survey = Survey(
                _DummyRover(),
                {"radius": 0.28, "max_step": 1.2, "max_goals": 16, "timeout_s": 60, "area": {"bounds": [-5, -5, 5, 5]}},
                root / "sessions.json",
                reg_dir,
                "http://127.0.0.1:19998",
            )
            w = 30
            bin_grid = {
                "frame": "odom",
                "origin": [-1.5, -1.5, 0.0],
                "width": w,
                "height": w,
                "resolution": 0.10,
                "cells_bin": b"\x00" * (w * w),
            }
            row = {"bindings": {}}
            res = survey.service(row, ROUTE, {
                "published_grid": bin_grid,
                "live_grid": bin_grid,
                "pose": [0.0, 0.0],
                "goal": [0.8, 0.0],
                "bounds": [-1.5, -1.5, 1.5, 1.5],
                "footprint_radius": 0.22,
                "max_step": 1.0,
            })
            self.assertEqual(res["state"], "WAYPOINT")
            self.assertIn(ROUTE, row["bindings"])

            # Draining state MUST immediately reject in-process calls just like HTTP calls!
            manifest["draining"] = True
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(PluginUnavailable):
                survey.service(row, ROUTE, {
                    "published_grid": bin_grid,
                    "live_grid": bin_grid,
                    "pose": [0.0, 0.0],
                    "goal": [0.8, 0.0],
                    "bounds": [-1.5, -1.5, 1.5, 1.5],
                })

    def test_orin_nx_two_container_compose_contract(self) -> None:
        compose_text = (ROOT / "compose" / "orin-nx-embedded.yaml").read_text(encoding="utf-8")
        self.assertIn("edge_realtime_node", compose_text)
        self.assertIn("enable_wheeled_adapter:=true", compose_text)
        self.assertIn("/opt/edge/scripts/embedded_control_plane.py", compose_text)
        self.assertIn("mem_limit: 256m", compose_text)
        self.assertIn("mem_limit: 384m", compose_text)
        # Ensure no legacy separate containers remain in the embedded Orin NX file
        for legacy_svc in ("edge-adapter-wheeled:", "slam-gnss-bridge:", "survey-providers:", "survey-session:"):
            self.assertNotIn(legacy_svc, compose_text)

    def test_las_field_importer_canopy_filtering_and_mapstore_publish(self) -> None:
        ox, oy = 554844.0, 3312825.0
        pts: list[tuple[float, float, float]] = []
        # 28m x 28m outdoor plaza & road at Z=16.0m
        for ix in range(-56, 57):
            for iy in range(-56, 57):
                x = ox + ix * 0.25
                y = oy + iy * 0.25
                pts.append((x, y, 16.0))
                # Overhanging tree canopy at Z=18.8m (`dz = 2.8m > 2.05m`) over clear road band `x in [3, 9]`
                if 12 <= ix <= 36 and -20 <= iy <= 20:
                    pts.append((x, y, 18.80))
                    pts.append((x, y, 19.20))
                # Solid building wall at `x = -10.0m`, `y in [-8, +8]`, `Z = 16.5..18.5m`
                if ix == -40 and -32 <= iy <= 32:
                    pts.append((x, y, 16.65))
                    pts.append((x, y, 17.40))
                    pts.append((x, y, 18.20))

        with tempfile.TemporaryDirectory() as td:
            las_path = Path(td) / "synthetic_outdoor.las"
            _write_synthetic_las(las_path, pts)
            hdr = inspect_las_header(las_path)
            self.assertEqual(hdr["point_count"], len(pts))
            lat, lon = transverse_mercator_to_wgs84(ox, oy, central_meridian_deg=120.0, false_easting_m=500000.0)
            self.assertAlmostEqual(lat, 29.9330272, places=4)
            self.assertAlmostEqual(lon, 120.5680267, places=4)

            compiled = compile_las_field_map(
                las_path,
                map_id="test-las-field",
                crop_bounds=[-14.0, -14.0, 14.0, 14.0],
                hd_resolution_m=0.25,
                twin_output_dir=Path(td) / "twin",
            )
            ms = MapStore(Path(td) / "mapstore")
            pub = ms.publish(compiled["publication_payload"])
            self.assertEqual(pub["status"], "ok")

            # Verify binary in-process corridor load returns `cells_bin` with zero JSON `cells` list
            loaded_corridor = ms.load({
                "map_id": "test-las-field",
                "revision": pub["map_ref"]["revision"],
                "corridor_bounds": [-8.0, -8.0, 10.0, 8.0],
                "binary_grid": True,
                "_inprocess": True,
            })
            cgrid = loaded_corridor["corridor_grid"]
            self.assertIn("cells_bin", cgrid)
            self.assertNotIn("cells", cgrid)

            twin = RealLasFieldTwinData(Path(td) / "twin")
            # Under overhanging canopy (x=6.0, y=0.0): must be FREE (`not is_occupied`) and `RTK_FLOAT` (fix=5)!
            self.assertFalse(twin.is_occupied(6.0, 0.0))
            self.assertEqual(twin.gnss_regime(6.0, 0.0)[0], 5)
            # Building wall at (x=-10.0, y=0.0): must be OCCUPIED, and adjacent road (-8.5, 0.0) in `NO_FIX` shadow!
            self.assertTrue(twin.is_occupied(-10.0, 0.0))
            self.assertEqual(twin.gnss_regime(-8.5, 0.0)[0], 0)
            # Open plaza at (x=0.0, y=0.0): `RTK_FIXED` (fix=4) and raycast hits wall at ~10m West
            self.assertEqual(twin.gnss_regime(0.0, 0.0)[0], 4)
            scan = twin.raycast_scan(0.0, 0.0, 0.0, num_rays=360)
            self.assertTrue(8.5 <= scan[0] <= 11.2)  # Ray index 0 points at -pi (West toward x=-10m wall)

        real_dir = Path(r"D:\project\外场模型")
        if real_dir.is_dir():
            real_las = sorted(real_dir.glob("*.las"))
            if real_las:
                headers = [inspect_las_header(p) for p in real_las]
                self.assertEqual(sum(h["point_count"] for h in headers), 332_019_490)

    def test_continuous_path_smoothing_eliminates_sharp_grid_corners(self) -> None:
        w, h, res = 40, 40, 0.4
        cells = [0] * (w * h)
        for y in range(h):
            for x in range(w):
                if x in (0, w - 1) or y in (0, h - 1):
                    cells[y * w + x] = 100
                if 15 <= x <= 26 and 0 <= y <= 20:
                    cells[y * w + x] = 100
        grid = {"frame": "map", "resolution": res, "width": w, "height": h, "origin": [0.0, 0.0, 0.0], "cells": cells}
        res_r = plan_survey_route({
            "published_grid": grid,
            "live_grid": grid,
            "pose": [3.0, 3.0],
            "goal": [13.0, 3.0],
            "bounds": [0.0, 0.0, 16.0, 16.0],
            "footprint_radius": 0.32,
            "max_step": 1.5,
            "execution_mode": "continuous_path",
            "clearance_margin_m": 0.4,
        })
        self.assertEqual(res_r["state"], "WAYPOINT")
        pts = res_r["through_points"]
        self.assertEqual(pts[0], [3.0, 3.0])
        self.assertEqual(pts[-1], [13.0, 3.0])
        self.assertLessEqual(len(pts), 256)
        # Every chord respects <= max_step and smooth corner-filleting keeps turn angles gentle (< 35 deg)
        for a, b in zip(pts, pts[1:]):
            self.assertLessEqual(math.dist(a, b), 1.5 + 1e-6)
        max_turn_deg = 0.0
        for a, b, c in zip(pts, pts[1:], pts[2:]):
            u = (b[0] - a[0], b[1] - a[1])
            v = (c[0] - b[0], c[1] - b[1])
            du, dv = math.hypot(*u), math.hypot(*v)
            if du > 1e-6 and dv > 1e-6:
                ang = math.degrees(math.acos(max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / (du * dv)))))
                max_turn_deg = max(max_turn_deg, ang)
        self.assertLess(max_turn_deg, 35.0)
        # Verify compose/orin-nx-embedded.yaml carries the low-slip wheeled pivot cap
        compose_text = (ROOT / "compose" / "orin-nx-embedded.yaml").read_text(encoding="utf-8")
        self.assertIn("max_pivot_angular_radps:=", compose_text)

    def test_whole_corridor_relay_merging_eliminates_mid_route_pivots(self) -> None:
        from exploration.survey_session import _corridor_box_points, _merge_corridor_relay_legs

        area = [-40.0, 0.0, 20.0, 70.0]
        # Real-field multi-hop stop: 林荫主干道 -> las_wp_210 -> las_wp_177 -> las_wp_144 -> 建筑连廊入口
        segs_out = [
            ([-15.2, 50.2], "paved"),
            ([-21.2, 35.8], "paved"),
            ([-14.0, 19.8], "paved"),
            ([-12.8, 11.8], "paved"),
        ]
        merged = _merge_corridor_relay_legs(
            [0.0, 55.0],
            segs_out,
            area_bounds=area,
            stop_index=1,
            tile_resolution_m=0.40,
            max_step_m=1.40,
        )
        # Entire 58 m bend fits inside native 0.40 m corridor subgrid -> single continuous leg, zero mid-route stops
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["stop_index"], 1)
        self.assertEqual(merged[0]["map_goal"], [-12.8, 11.8])
        self.assertEqual(len(merged[0]["corridor_waypoints"]), 4)
        cbox = _corridor_box_points([[0.0, 55.0], *(p for p, _ in merged[0]["corridor_waypoints"])], area, pad=4.2)
        # Bounding box encloses the western bend at las_wp_177 (-21.2, 35.8) with full margin
        self.assertLessEqual(cbox[0], -25.0)
        self.assertGreaterEqual(cbox[2], 4.0)

        # Ultra-fine 0.15 m map automatically splits long routes to preserve native tile resolution
        fine_merged = _merge_corridor_relay_legs(
            [0.0, 55.0],
            segs_out,
            area_bounds=area,
            stop_index=1,
            tile_resolution_m=0.15,
            max_step_m=1.40,
        )
        self.assertGreater(len(fine_merged), 1)
        self.assertIsNone(fine_merged[0]["stop_index"])
        self.assertEqual(fine_merged[-1]["stop_index"], 1)


if __name__ == "__main__":
    unittest.main()
