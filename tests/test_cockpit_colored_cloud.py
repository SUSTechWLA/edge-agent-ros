"""Read-only cockpit preview of registered PointCloud2 geometry and source RGB (SDD-071)."""
import base64
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "console" / "server"))
sys.path.insert(0, str(ROOT))
import cockpit_streams as streams
from edge_contracts.spatial_facts import rotation

IDENTITY = rotation((0, 0, 0), (0, 0, 0, 1))


def sample(rows, *, frame="base_test", color="rgb", big=False, sec=17, ns=250000000):
    width, height = len(rows[0]), len(rows)
    fields = [SimpleNamespace(name=axis, offset=off, datatype=7, count=1)
              for axis, off in zip("xyz", (0, 4, 8))]
    if color:
        fields.append(SimpleNamespace(name=color, offset=16, datatype=7 if color == "rgb" else 6, count=1))
    step = 28
    row_step = width * step + 8
    raw = bytearray(b"\xff" * (row_step * height))
    order = ">" if big else "<"
    for y, row in enumerate(rows):
        for x, (point, rgb) in enumerate(row):
            offset = y * row_step + x * step
            struct.pack_into(order + "fff", raw, offset, *point)
            struct.pack_into(order + "I", raw, offset + 16, rgb)
    return SimpleNamespace(header=SimpleNamespace(frame_id=frame, stamp=SimpleNamespace(sec=sec, nanosec=ns)),
                           fields=fields, width=width, height=height, point_step=step, row_step=row_step,
                           is_bigendian=big, data=raw)


def decoded(preview):
    xyz = list(struct.iter_unpack("<hhh", base64.b64decode(preview["xyz_mm_b64"])))
    rgb = list(struct.iter_unpack("BBB", base64.b64decode(preview["rgb8_b64"])))
    return xyz, rgb


class ColoredCloudTest(unittest.TestCase):
    def test_color_stays_paired_after_padded_rows_transform_and_invalid_points(self):
        rows = [[((1, 0, .5), 0x004520E1), ((float("nan"), 1, 1), 0)],
                [((0, 2, .25), 0xFFA73D10), ((80, 1, 1), 0)]]
        matrix = rotation((.25, 0, .5), (0, 0, 1, 0))
        for big, color in ((False, "rgb"), (True, "rgba")):
            with self.subTest(big=big, color=color):
                preview = streams.registered_cloud_preview(sample(rows, big=big, color=color), matrix)
                self.assertEqual(preview["count"], 2)
                xyz, rgb = decoded(preview)
                self.assertEqual(xyz, [(-750, 0, 1000), (250, -2000, 750)])
                self.assertEqual(rgb, [(0x45, 0x20, 0xE1), (0xA7, 0x3D, 0x10)])

    def test_missing_or_invalid_color_keeps_only_available_geometry(self):
        rows = [[((1, 2, 3), 0x112233)]]
        for change in ("absent", "overlaps_xyz", "unsupported_type"):
            with self.subTest(change=change):
                msg = sample(rows, color=None if change == "absent" else "rgb")
                if change == "overlaps_xyz":
                    msg.fields[-1].offset = 4
                if change == "unsupported_type":
                    msg.fields[-1].datatype = 2
                preview = streams.registered_cloud_preview(msg, IDENTITY)
                self.assertEqual(decoded(preview), ([(1000, 2000, 3000)], []))
        msg = sample(rows)
        msg.data.pop()
        self.assertIsNone(streams.registered_cloud_preview(msg, IDENTITY))

    def test_bounded_sampler_retains_point_color_associations(self):
        row = [((i * .001, 0, 1), (i % 256) << 8) for i in range(5000)]
        preview = streams.registered_cloud_preview(sample([row]), IDENTITY)
        xyz, rgb = decoded(preview)
        self.assertEqual((len(xyz), len(rgb), preview["count"]), (768, 768, 768))
        self.assertTrue(all(color == (0, pt[0] % 256, 0) for pt, color in zip(xyz, rgb)))

    def test_callback_and_both_readers_bind_frame_topic_clock_and_age(self):
        hub = streams.CockpitStreamHub(None)
        hub._node = SimpleNamespace(environment="simulation", sim_clock=17.30)
        hub._body_frame = "base_test"
        topic = "/camera/camera/depth/color/points"
        hub._cloud_topics["rgbd_cloud"] = topic
        msg = sample([[((1, 2, 1), 0x785634)]])
        with patch.object(streams.time, "monotonic", return_value=80):
            hub._on_registered_cloud(msg, "rgbd_cloud")
            summary = hub.summary({})
            scene = hub.frame_for_sensor("scene3d", {})
            camera = hub.frame_for_sensor("d435", {})
            for status in (summary["hotspots"]["d435"], camera):
                self.assertTrue(status["fresh"])
                self.assertTrue(status["cloud_fresh"])
                self.assertEqual(status["cloud_topic"], topic)
                self.assertFalse(status["rgb_fresh"])
                self.assertFalse(status["depth_fresh"])
            self.assertIsNone(camera["rgb"])
            self.assertIsNone(camera["depth"])
            cloud = scene["rgbd_cloud"]
            self.assertEqual(cloud, summary["rgbd_cloud"])
            self.assertEqual(cloud["topic"], topic)
            self.assertEqual(cloud["stamp_ns"], "17250000000")
            self.assertEqual((cloud["frame"], cloud["source_frame"], cloud["registration"]),
                             (scene["body_frame"], summary["body_frame"], "same_frame"))
            self.assertEqual(decoded(cloud), ([(1000, 2000, 1000)], [(120, 86, 52)]))
        with patch.object(streams.time, "monotonic", return_value=83):
            hub._on_registered_cloud(msg, "rgbd_cloud")  # Repeating the same stamp cannot extend its lifetime.
            self.assertIsNone(hub.summary({})["rgbd_cloud"])
            self.assertFalse(hub.frame_for_sensor("d435", {})["fresh"])
            hub._rgb, hub._rgb_mono = {"width": 1}, 83
            camera = hub.frame_for_sensor("d435", {})
            self.assertTrue(camera["fresh"])
            self.assertTrue(camera["rgb_fresh"])
            self.assertFalse(camera["depth_fresh"])
            self.assertFalse(camera["cloud_fresh"])
        hub._node.sim_clock = 30
        self.assertIsNone(hub.summary({})["rgbd_cloud"])

    def test_missing_tf_or_stale_stamp_suppresses_new_layer_and_keeps_lidar(self):
        hub = streams.CockpitStreamHub(None)
        hub._node = SimpleNamespace(environment="simulation", sim_clock=19)
        hub._body_frame = "base_test"
        rows = [[((1, 0, .5), 0x8899AA)]]
        hub._front_lidar = {"points_3d": [[2, 1, .3]]}
        with patch.object(streams.time, "monotonic", return_value=80):
            hub._front_lidar_mono = 80
            for msg in (sample(rows, frame="camera", sec=18), sample(rows, sec=7), sample(rows, sec=80)):
                hub._on_registered_cloud(msg, "rgbd_cloud")
                summary = hub.summary({})
                self.assertIsNone(summary["rgbd_cloud"])
                self.assertEqual(summary["cloud_3d"], [[2, 1, .3, 0]])

    def test_lidar_pixel_and_source_follow_the_same_color_and_skip_invalid_records(self):
        rows = [[((1, 0, .5), 0xFFC34109), ((float("nan"), 0, 1), 0), ((2, 0, 1), 0)]]
        for big in (False, True):
            msg = sample(rows, big=big)
            for name, fmt, offset in (("lidar_id", 2, 20), ("u", 4, 22), ("v", 4, 24)):
                msg.fields.append(SimpleNamespace(name=name, datatype=fmt, count=1, offset=offset))
            order = ">" if big else "<"
            for i in range(3):
                struct.pack_into(order + "BxHH", msg.data, i * msg.point_step + 20, int(i == 2), 98+i, 270+i)
            result = streams.registered_cloud_preview(msg, IDENTITY, lidar_color=True)
            self.assertEqual(decoded(result)[1], [(195, 65, 9), (0, 0, 0)])
            self.assertEqual(base64.b64decode(result["lidar_id_b64"]), bytes([0, 1]))
            self.assertEqual(list(struct.iter_unpack("<HH", base64.b64decode(result["pixel_uv_b64"]))),
                             [(98,270), (100,272)])
        self.assertIsNone(streams.registered_cloud_preview(sample(rows, color=None), IDENTITY, lidar_color=True))

    def test_pair_uses_identical_image_stamp_and_survives_asynchronous_delivery(self):
        hub = streams.CockpitStreamHub(None)
        hub._node = SimpleNamespace(environment="simulation", sim_clock=17.5)
        hub._body_frame = "base_test"
        hub._color_image_topic = hub._rgb_topic = "/camera/rgb"
        hub._cloud_topics["colored_lidar_cloud"] = "/sim/colored"
        cloud = sample([[((1, 0, .5), 0x818283)]])
        img = SimpleNamespace(header=cloud.header, width=1, height=1, step=3, encoding="rgb8", data=bytes([129,130,131]))
        with patch.object(streams.time, "monotonic", return_value=80):
            hub._on_registered_cloud(cloud, "colored_lidar_cloud")
            self.assertIsNone(hub.summary({})["lidar_color_image"])
            hub._on_rgb(img)
            first = hub.summary({})
            self.assertEqual(first["colored_lidar_cloud"]["stamp_ns"], first["lidar_color_image"]["stamp_ns"])
        cloud = sample([[((2, 0, 1), 0x123456)]], ns=500000000)
        with patch.object(streams.time, "monotonic", return_value=80.3):
            hub._on_registered_cloud(cloud, "colored_lidar_cloud")
            second = hub.summary({})
            self.assertEqual(second["colored_lidar_cloud"], first["colored_lidar_cloud"])
            self.assertEqual(second["lidar_color_image"], first["lidar_color_image"])
        with patch.object(streams.time, "monotonic", return_value=81.1):
            newer = hub.summary({})
            self.assertIsNone(newer["lidar_color_image"])
            self.assertEqual(newer["colored_lidar_cloud"]["stamp_ns"], "17500000000")
            hub.reset_time()
            self.assertIsNone(hub.summary({})["colored_lidar_cloud"])


if __name__ == "__main__":
    unittest.main()
