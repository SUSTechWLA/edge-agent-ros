"""Numerical regressions for spatial four-hole calibration, including negative controls."""
import copy
from pathlib import Path
import unittest

import cv2
import numpy as np

from calibration import circle_target as board


from system.four_hole_scene import K, HOLES, POSES, PROFILE, SENSORS, cloud, render


class CircleTargetTest(unittest.TestCase):
    def test_camera_requires_complete_decoding_and_metric_geometry(self):
        axis, t = POSES[0]
        rgb = render(axis,t)
        marks = board.marker_corners(rgb)
        self.assertEqual(set(marks),{1,2,3,4})
        def read(image, profile):
            return board.recognize("four_hole_board",image,K,{"solver":profile},{})[0]["features"]
        self.assertEqual(read(rgb,{})["condition"],"board_geometry_required")
        partial = read(render(axis,t,omit=(4,)),PROFILE)
        self.assertEqual(partial["condition"],"partial_markers")
        self.assertNotIn("board_plane",partial)
        mismatch = copy.deepcopy(PROFILE)
        mismatch["four_hole_board"]["marker_size_m"] = .16
        self.assertEqual(read(rgb,mismatch)["condition"],"marker_geometry_mismatch")
        plane = read(rgb,PROFILE)["board_plane"]
        np.testing.assert_allclose(plane["center_m"], t, atol=.004)
        with self.assertRaises(ValueError):
            board.dimensions({"four_hole_board":{"hole_diameter_m":float("nan")}})

    def test_point_cloud_requires_four_independent_circular_rims(self):
        axis,t = POSES[1]
        for holes in ([], HOLES[:3], HOLES*np.array([1.15,1.])):
            self.assertIsNone(board.observe_lidar(cloud(axis,t,"left",holes),PROFILE))
        sample = board.observe_lidar(cloud(axis,t,"left"),PROFILE)
        self.assertIsNotNone(sample)
        rotation,offset = SENSORS["left"]
        np.testing.assert_allclose(rotation@sample["center_m"]+offset, t, atol=.004)

    def test_oblique_depth_edges_require_four_separate_measured_holes(self):
        rng = np.random.default_rng(7419)
        plane = np.array([.3, -.18, 1.7])
        basis = cv2.Rodrigues(np.array([.22, -.37, .12]))[0]
        xy = rng.uniform([-.6, -.46], [.6, .46], (18000, 2))
        radius = .12
        # The fourth rim has many split returns on the panel near the edge. A triangle alone
        # must not admit this window. Actual rays through that fourth hole are required.
        angles = np.linspace(0., 2*np.pi, 40, endpoint=False)
        speckles = HOLES[3] + .70*radius*np.column_stack([np.cos(angles), np.sin(angles)])
        profile = {**PROFILE, "_hint_center_m": plane}

        def returns(holes, depth, fourth_core=True):
            centers = np.asarray(holes)
            distance = np.linalg.norm(xy[:, None]-centers, axis=2)
            through = distance.min(axis=1) < radius
            front = np.vstack([xy[~through], speckles])
            # Every background hit stays on its own sensor ray through the plane.
            projected = xy[through]@basis[:, :2].T + plane
            if not fourth_core:
                projected = projected[distance[through, -1] > .65*radius]
            return np.vstack([front@basis[:, :2].T+plane, projected*(1+depth)])

        sample = board.observe_lidar(returns(HOLES, .12), profile)
        self.assertIsNotNone(sample)
        self.assertEqual(len(sample["rim_evidence"]), 4)
        self.assertTrue(all(r["paired_edge_sectors"] >= 12 for r in sample["rim_evidence"]))
        observed = np.array(sample["holes_m"])
        truth = HOLES@basis[:, :2].T+plane
        self.assertLess(np.max(np.min(np.linalg.norm(observed[:, None]-truth, axis=2), axis=1)), .005)
        for negative in (returns(HOLES[:3], .12), returns(HOLES, .01),
                         returns(HOLES, .12, fourth_core=False),
                         returns(np.vstack([HOLES[:3], HOLES[3]+[.04, .04]]), .12)):
            self.assertIsNone(board.observe_lidar(negative, profile))

    def test_depth_seed_pairs_share_one_original_measurement(self):
        # Two valid observed sides can have an initially biased third distance. Only their
        # common measured center establishes that they came from the same extracted plane.
        points = np.array([[0., 0., 2.], [.5, 0., 2.], [-.03, .4, 2.]])
        spacing = np.array([.5, .4])
        pairs = [points[[0, 1]], points[[0, 2]]]
        proposed = list(board._depth_seeds(pairs, spacing, .12))
        self.assertEqual(len(proposed), 1)
        self.assertEqual(set(map(tuple, proposed[0])), set(map(tuple, points)))
        self.assertEqual(len(board._depth_seeds([*pairs, points], spacing, .12)), 1)
        different_plane = pairs[1] + [0., 0., .002]
        self.assertEqual(len(board._depth_seeds([pairs[0], different_plane], spacing, .12)), 0)

    def test_ambiguity_depends_on_validated_four_hole_measurements(self):
        rng = np.random.default_rng(1964)
        xy = rng.uniform([-.47, -.39], [.47, .39], (14000, 2))
        spacing, radius = np.array([.5, .4]), .12
        through = np.linalg.norm(xy[:, None]-HOLES, axis=2).min(axis=1) < radius

        def panel(offset):
            plane = np.column_stack([xy, np.zeros(len(xy))])+offset
            returns = plane.copy()
            returns[through] *= 1.12  # Actual rays pass through the four disks to a distant wall.
            centers = np.column_stack([HOLES, np.zeros(4)])+offset
            return returns, centers

        a, first = panel([-.59, 0., 2.])
        b, second = panel([.59, .03, 2.])
        scene = np.vstack([a,b])
        seeds = [first[:3], first[[3, 0, 2]]]
        wrong = first[:3]+[0., 0., .06]
        self.assertIsNone(board._depth_constellation(scene, wrong, spacing, radius))
        for group in ([wrong, *seeds], [*seeds, wrong]):
            state, observation = board._unique_depth_constellation(scene, group, spacing, radius)
            self.assertEqual(state, "found")
            observed = np.asarray(observation["holes_m"])
            self.assertLess(np.linalg.norm(first[:, None]-observed, axis=2).min(axis=1).max(), .004)
        self.assertIsNotNone(board._depth_constellation(scene, second[:3], spacing, radius))
        self.assertIsNone(board.observe_lidar(scene, {**PROFILE, "_hint_center_m": [0., 0., 2.]}))
        self.assertEqual(board._unique_depth_constellation(scene, [*seeds, second[:3]], spacing, radius),
                         ("ambiguous", None))
        self.assertEqual(board._unique_depth_constellation(scene, [wrong], spacing, radius), ("missing", None))
        extra = [wrong+[0., .001*i, 0.] for i in range(8)]
        self.assertEqual(board._unique_depth_constellation(scene, [seeds[0], *extra], spacing, radius),
                         ("ambiguous", None))

    def test_equivalent_measurements_require_the_same_plane_and_four_centers(self):
        centers = np.column_stack([HOLES, np.full(4, 2.)])
        a = dict(normal=[0., 0., 1.], offset_m=2., holes_m=centers.tolist())
        b = dict(a, holes_m=centers[[1, 3, 2, 0]].tolist())
        self.assertTrue(board._same_depth_constellation(a, b, .12))
        self.assertFalse(board._same_depth_constellation(a, dict(b, offset_m=2.00001), .12))
        self.assertFalse(board._same_depth_constellation(a, dict(b, normal=[0., .00001, 1.]), .12))
        perturbed = centers.copy()
        perturbed[1, 0] += .00015
        self.assertFalse(board._same_depth_constellation(a, dict(b, holes_m=perturbed.tolist()), .12))

    def test_partial_lidar_rims_only_inform_view_selection(self):
        axis,t = POSES[1]
        r_board = cv2.Rodrigues(np.asarray(axis, dtype=float))[0]
        r_sensor,t_sensor = SENSORS["left"]
        hint = (np.asarray(t)-t_sensor) @ r_sensor
        profile = {**PROFILE, "_hint_center_m": hint}
        for count in (2, 3):
            result = board.inspect_lidar(cloud(axis,t,"left",HOLES[:count]),profile)
            self.assertIsNone(result["plane"])
            self.assertEqual(result["observed_hole_count"], count)
            partial = result["partial_holes"]
            self.assertEqual(partial["usage"], "view_planning_only")
            actual = np.asarray(partial["centers_m"]) @ r_sensor.T + t_sensor
            expected = HOLES[:count] @ r_board[:, :2].T + t
            nearest = np.linalg.norm(expected[:,None,:] - actual[None,:,:],axis=2)
            self.assertLess(float(nearest.min(axis=1).max()),.006)
        for holes in ([], HOLES[:1], HOLES[:2]*1.25):
            result = board.inspect_lidar(cloud(axis,t,"left",holes),profile)
            self.assertEqual(result, {"plane":None, "observed_hole_count":0})
        partial_cloud = cloud(axis,t,"left",HOLES[:3])
        self.assertNotIn("partial_holes", board.inspect_lidar(partial_cloud, PROFILE))
        complete = board.inspect_lidar(cloud(axis,t,"left"),profile)
        self.assertEqual(complete["observed_hole_count"],4)
        self.assertIsNotNone(complete["plane"])
        self.assertNotIn("partial_holes", complete)

    def test_partial_decoded_pixels_only_support_view_planning(self):
        axis,t=POSES[2]
        def features(omit):
            return board.recognize("four_hole_board",render(axis,t,omit=omit),K,{"solver":PROFILE},{})[0]["features"]
        for omitted in ((4,),(4,3)):
            result=features(omitted)
            self.assertEqual(result["condition"],"partial_markers")
            self.assertNotIn("board_plane",result)
            plane=result["planning_plane"]
            self.assertNotIn("holes_m",plane)
            self.assertEqual(plane["corner_count"],4*(4-len(omitted)))
            self.assertEqual(np.shape(plane["all_marker_corners_m"]),(16,3))
            self.assertEqual(plane["usage"],"view_planning_only")
            self.assertEqual(plane["marker_modules_per_side"],8)
            np.testing.assert_allclose(plane["center_m"],t,atol=.012)
            rot=cv2.Rodrigues(np.array(axis))[0]
            np.testing.assert_allclose(plane["projective_hole_centers_m"],HOLES@rot[:,:2].T+t,atol=.014)
        self.assertNotIn("planning_plane",features((1,2,4)))
        marks=board.marker_corners(render(axis,t,omit=(4,3)))
        marks[2]=marks[1]+np.array([1.,0.])
        self.assertIsNone(board._planning_plane(marks,K,PROFILE))
        marks=board.marker_corners(render(axis,t,omit=(3,)))
        marks[2][0]+=[11.,-8.]
        self.assertIsNone(board._planning_plane(marks,K,PROFILE))
        image=render(axis,t,omit=(4,))
        self.assertFalse(board.marker_corners(np.concatenate([image,image],axis=1)))

    def test_original_gazebo_partial_capture_returns_measured_and_predicted_geometry_separately(self):
        # Fixed-board/rover run fixed-cal-e3b79f8d8516 stalled here after its fifth move.
        path=Path(__file__).parent/"fixtures"/"fixed-rover-partial-markers.npz"
        with np.load(path,allow_pickle=False) as frame:
            result=board.recognize("four_hole_board",frame["rgb"],frame["k"],{"solver":PROFILE},{})[0]["features"]
        self.assertEqual(result["marker_ids"],[1,3,4])
        self.assertNotIn("board_plane",result)
        self.assertEqual(result["condition"],"partial_markers")
        pose=result["planning_plane"]
        self.assertEqual((pose["corner_count"],len(pose["all_marker_corners_m"])),(12,16))
        self.assertLess(pose["reprojection_rms_px"],1.0)
        self.assertEqual(pose["marker_modules_per_side"],8)

    def test_two_sensors_multiview_recovery_and_disjoint_validation(self):
        observations=[]
        for i,(axis,t) in enumerate(POSES):
            marks = board.marker_corners(render(axis,t))
            cam = board._camera_plane(marks,K,PROFILE)
            lidars = {role:board.observe_lidar(cloud(axis,t,role),PROFILE) for role in SENSORS}
            self.assertIsNotNone(cam)
            self.assertTrue(all(p is not None for p in lidars.values()))
            observations.append(dict(id=str(i),camera=cam,lidars=lidars))
        fit = board.fit_extrinsics(observations[:3],PROFILE)
        result = board.verify_extrinsics(fit,observations[3:],PROFILE)
        self.assertEqual(result["status"],"VERIFIED")
        for role,(rot,t) in SENSORS.items():
            tf=result["transforms"][role]
            np.testing.assert_allclose(tf["translation_m"],t,atol=.01)
            self.assertLess(tf["validation"]["max_hole_error_m"],.012)
        with self.assertRaisesRegex(ValueError,"repeated observation"):
            board.verify_extrinsics(fit,[observations[0], observations[3]],PROFILE)
        tampered = copy.deepcopy(fit)
        tampered["transforms"]["right"]["translation_m"][0]+=.05
        with self.assertRaises(ValueError):
            board.verify_extrinsics(tampered,observations[3:],PROFILE)

    def test_cluttered_room_and_upper_fov_grazed_rim_recovery(self):
        """AC-39(3): Local-neighborhood RANSAC & max_gap<=10 recover four holes in cluttered rooms + grazed upper rim."""
        axis, shift = POSES[1]
        r_sensor, t_sensor = SENSORS["left"]
        # Generate pure board in camera frame, clip top ~115 deg cap of upper holes (y_board < -0.20 + 0.065),
        # and add 35,000 indoor floor/wall/desk clutter points within [0.5, 4.2] m.
        rng = np.random.default_rng(1201)
        xy = rng.uniform([-.7, -.5], [.7, .5], size=(9000, 2))
        for hole in HOLES:
            xy = xy[np.linalg.norm(xy - hole, axis=1) > .12]
        # Top holes sit at y_board = +0.20 (rim [+0.08, +0.32]); clip top cap > 0.255 so top ~125 deg is eroded.
        xy = xy[~((xy[:, 1] > 0.255) & ((abs(xy[:, 0] - 0.25) < 0.16) | (abs(xy[:, 0] + 0.25) < 0.16)))]
        board_pts = np.column_stack((xy, rng.normal(0.0, 0.0015, len(xy))))
        rot_board = cv2.Rodrigues(np.asarray(axis))[0]
        board_cam = board_pts @ rot_board.T + shift

        clutter = np.concatenate([
            # Large floor slab, side walls, rear wall, and desk surface in front/sides (~35,000 pts)
            rng.uniform([-1.8, 0.32, 0.6], [1.8, 0.36, 4.1], size=(14000, 3)),
            rng.uniform([-1.95, -1.2, 0.7], [-1.90, 0.4, 4.1], size=(8000, 3)),
            rng.uniform([1.70, -1.2, 0.7], [1.75, 0.4, 4.1], size=(7000, 3)),
            rng.uniform([-1.2, -0.7, 2.75], [1.2, 0.4, 2.76], size=(6000, 3)),
        ])
        pts_sensor = (np.concatenate((board_cam, clutter)) - t_sensor) @ r_sensor
        prof = {**PROFILE, "capture_range_m": [0.4, 4.5]}
        sample = board.observe_lidar(pts_sensor, prof)
        self.assertIsNotNone(sample)
        np.testing.assert_allclose(r_sensor @ sample["center_m"] + t_sensor, shift, atol=.006)

        # Negative control: clipping > 185 deg of one upper hole rim (y_board > 0.18) must still fail closed.
        xy_bad = xy[~((xy[:, 1] > 0.18) & (abs(xy[:, 0] - 0.25) < 0.16))]
        board_bad = np.column_stack((xy_bad, rng.normal(0.0, 0.0015, len(xy_bad)))) @ rot_board.T + shift
        pts_bad = (np.concatenate((board_bad, clutter)) - t_sensor) @ r_sensor
        self.assertIsNone(board.observe_lidar(pts_bad, prof))

    def test_ac40_real_robot_cone_clipped_upper_holes_and_raw_speckles(self):
        """AC-40(1): Full-width +52 deg Mid-360 upper-cone clip + raw interior speckles recover 4 holes; 3-hole rejects."""
        import math
        from edge_contracts.spatial_facts import rotation as _rot

        # Exact 20:11 LingAo geometry: front_mid360 [0.215, 0, 0.20] pitched down +40 deg; board center ~ [1.68, 0.12, 1.80]
        m_bl = np.asarray(_rot([0.215, 0.0, 0.20], [0.0, 0.3418, 0.0, 0.93986]))
        r_bl, t_bl = m_bl[:, :3], m_bl[:, 3]
        board_center_base = np.array([2.66, 0.12, 0.50])
        rng = np.random.default_rng(2011)
        xy = rng.uniform([-0.7, -0.5], [0.7, 0.5], size=(9500, 2))
        holes_only_3 = HOLES[:3]

        def build_cloud(holes_list):
            p2 = xy.copy()
            for hole in holes_list:
                p2 = p2[np.linalg.norm(p2 - hole, axis=1) > 0.12]
            # Add 15 raw split-beam grazing edge speckles inside [0.55R, 0.74R] around upper holes
            speckles = np.vstack([
                hole + np.column_stack((np.cos(a), np.sin(a))) * rng.uniform(0.072, 0.088, size=8)[:, None]
                for hole in holes_list
                for a in [np.linspace(0.2, 5.8, 8)]
            ])
            p2 = np.vstack((p2, speckles))
            # Board is vertical at x_base=2.66, y_base=0.12 - p2_x, z_base=0.50 + p2_y
            pts_base = np.column_stack((
                np.full(len(p2), board_center_base[0]) + rng.normal(0.0, 0.002, len(p2)),
                board_center_base[1] - p2[:, 0],
                board_center_base[2] + p2[:, 1],
            ))
            pts_lidar = (pts_base - t_bl) @ r_bl
            # Physical +52 deg upper cone cutoff across the ENTIRE board width!
            el_deg = np.degrees(np.arctan2(pts_lidar[:, 2], np.hypot(pts_lidar[:, 0], pts_lidar[:, 1])))
            pts_lidar = pts_lidar[el_deg <= 52.0]
            # Realistic indoor clutter: floor (z_base ~ 0), left/right walls, rear wall behind board (x_base ~ 3.6 m)
            clutter_base = np.concatenate([
                rng.uniform([0.3, -2.2, -0.02], [4.2, 2.2, 0.02], size=(16000, 3)),
                rng.uniform([0.4, 1.85, 0.0], [4.2, 1.92, 1.6], size=(8000, 3)),
                rng.uniform([0.4, -1.35, 0.0], [4.2, -1.28, 1.6], size=(8000, 3)),
                rng.uniform([3.55, -2.2, 0.0], [3.62, 2.2, 1.6], size=(8000, 3)),
            ])
            clutter_lidar = (clutter_base - t_bl) @ r_bl
            return np.vstack((pts_lidar, clutter_lidar))

        prof = {**PROFILE, "capture_range_m": [0.4, 4.5]}
        sample = board.observe_lidar(build_cloud(HOLES), prof)
        self.assertIsNotNone(sample)
        holes_base = (np.asarray(sample["holes_m"]) @ r_bl.T) + t_bl
        expected_base = np.column_stack((
            np.full(4, board_center_base[0]),
            board_center_base[1] - HOLES[:, 0],
            board_center_base[2] + HOLES[:, 1],
        ))
        err = np.max(np.linalg.norm(
            np.sort(holes_base, axis=0) - np.sort(expected_base, axis=0), axis=1
        ))
        self.assertLess(err, 0.005)
        # 3-hole board under exact same cone clipping + speckles MUST still fail closed!
        self.assertIsNone(board.observe_lidar(build_cloud(holes_only_3), prof))

    def test_live_workbench_caches_lidar_ransac_at_1hz_for_fast_preview(self):
        from unittest.mock import patch
        from calibration.board_provider import LiveWorkbenchView

        profile = {
            "robot_id": "lingao-test",
            "environment": "hardware",
            "camera": {"id": "d435", "topic": "/cam/raw", "info_topic": "/cam/info", "frame": "cam_opt"},
            "lidars": [{"id": "front", "topic": "/livox/raw", "frame": "front_mid360", "wire_frame": "livox_frame"}],
            "four_hole_board": PROFILE["four_hole_board"],
            "solver": {"capture_range_m": [0.4, 4.5]},
        }
        view = LiveWorkbenchView(profile, "/tmp")
        xyz = np.column_stack((np.full(200, 2.5), np.linspace(-0.5, 0.5, 200), np.linspace(-0.3, 0.3, 200)))
        inten = np.full(200, 120.0, dtype=np.float32)
        tag = np.zeros(200, dtype=np.uint8)
        fake_board = {
            "center_m": [2.5, 0.0, 0.0],
            "normal": [1.0, 0.0, 0.0],
            "holes_m": [[2.5, -0.25, 0.2], [2.5, 0.25, 0.2], [2.5, 0.25, -0.2], [2.5, -0.25, -0.2]],
            "plane_rms_m": 0.005,
            "point_count": 200,
        }
        now_box = [100.0]
        calls = []

        def fake_observe(pts, cfg, *, diagnostics):
            calls.append(len(pts))
            return fake_board

        with patch("calibration.board_provider.time.monotonic", side_effect=lambda: now_box[0]), \
             patch("calibration.circle_target.observe_lidar", side_effect=fake_observe):
            for idx, t_s in enumerate((100.0, 100.25, 100.55)):
                now_box[0] = t_s
                view.lidar_ring.append((int(t_s * 1e9), int(t_s * 1e9), t_s, xyz, inten, tag))
                snap = view._compute_snapshot()
                self.assertTrue(snap["lidar"]["lidar_board"]["detected"])
                self.assertGreater(snap["lidar"]["cloud"]["count"], 0)
            # 3 fast preview calls within 0.55s invoke heavy RANSAC only once
            self.assertEqual(len(calls), 1)
            # After 1.0s TTL expires with a fresh frame, RANSAC refreshes once more
            now_box[0] = 101.10
            view.lidar_ring.append((int(101.10 * 1e9), int(101.10 * 1e9), 101.10, xyz, inten, tag))
            snap2 = view._compute_snapshot()
            self.assertTrue(snap2["lidar"]["lidar_board"]["detected"])
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
