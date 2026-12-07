import base64
from collections import deque
import importlib.util
from pathlib import Path
import struct
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "livox_quality", ROOT / "capabilities/hardware-autonomy/releases/livox-1.2.6-transport1/quality.py"
)
quality = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(quality)


def b64(data):
    return base64.b64encode(data).decode("ascii")


def snapshot():
    bmp = b64(b"BM" + struct.pack("<I", 54) + bytes(48))
    image = {"stamp_ns": "40", "topic": "/rgb", "bmp_base64": bmp}
    return {"cockpit": {
        "hotspots": {"front_mid360": {"fresh": True, "topic": "/front"},
                     "rear_mid360": {"fresh": True}, "d435": {"depth_fresh": True, "rgb_fresh": True,
                                                             "rgb_topic": "/rgb"}},
        "body_frame": "body", "cloud_3d_b64": b64(b"".join(struct.pack("<hhhh", 1, 2, 3, i) for i in range(3))),
        "colored_lidar_cloud": {"count": 2, "depth_gated": True, "stamp_ns": "40", "topic": "/front",
                                "frame": "body", "source_frame": "laser", "source_id": "lidar_camera_rgb",
                                "image_topic": "/rgb", "registration": "calibrated_extrinsic",
                                "calibration_revision": "rev-1", "xyz_mm_b64": b64(bytes(12)),
                                "rgb8_b64": b64(bytes(6))},
        "rgb_preview": image.copy(), "lidar_color_image": image.copy(), "calibration": {"revision": "rev-1"},
    }}


class LivoxStartupQualityTests(unittest.TestCase):
    def series(self):
        pages = deque((t / 2, (1000 + t, [3700, 2200, 650], 700, "rev-1")) for t in range(31))
        reports = deque((t, [100 + t * 10, 500 + t * 10]) for t in range(16))
        return pages, reports

    def test_healthy_window_needs_live_frames_and_all_three_physical_sources(self):
        self.assertEqual(quality.page_frame(snapshot()), (40, [1, 1, 1], 2, "rev-1"))
        result = quality.evaluate(*self.series(), 15, 15)
        self.assertEqual(result["lidar"]["rear"], {"frames": 150, "hz": 10.0})
        self.assertEqual(result["distinct_paired_rgb_stamps"], 31)
        self.assertEqual(result["calibration_revision"], "rev-1")

    def test_partial_cloud_missing_color_and_stale_or_mismatched_source(self):
        cases = [
            (("cloud_3d_b64",), b64(struct.pack("<hhhh", 1, 2, 3, 2)), "前雷达"),
            (("hotspots", "d435", "depth_fresh"), False, "深度没有新帧"),
            (("colored_lidar_cloud", "depth_gated"), False, "深度门控"),
            (("colored_lidar_cloud", "count"), 0, "真彩点云为空"),
            (("colored_lidar_cloud", "rgb8_b64"), "", "RGB 编码"),
            (("colored_lidar_cloud", "calibration_revision"), "rev-2", "标定版本"),
            (("lidar_color_image", "stamp_ns"), "41", "时间戳或话题"),
            (("rgb_preview", "topic"), "/another", "时间戳或话题"),
        ]
        for fields, value, message in cases:
            with self.subTest(fields=fields):
                data = snapshot()
                obj = data["cockpit"]
                for key in fields[:-1]:
                    obj = obj[key]
                obj[fields[-1]] = value
                with self.assertRaisesRegex(ValueError, message):
                    quality.page_frame(data)

    def test_stalled_reset_and_slow_counter_fail_despite_valid_page(self):
        for where, replacement, reason in [(3, 520, "停滞"), (5, 0, "回退"), (15, 0, "收帧率")]:
            with self.subTest(reason=reason):
                pages, reports = self.series()
                if reason == "收帧率":
                    reports = deque((t, [100 + t * 10, 500 + t * 4]) for t in range(16))
                else:
                    reports[where][1][1] = replacement
                with self.assertRaisesRegex(ValueError, reason):
                    quality.evaluate(pages, reports, 15, 15)

    def test_frozen_page_missing_reports_and_recovery_window(self):
        pages, reports = self.series()
        frozen = deque((t, (10, *data[1:])) for t, data in pages)
        with self.assertRaisesRegex(ValueError, "时间戳停滞"):
            quality.evaluate(frozen, reports, 15, 15)
        with self.assertRaisesRegex(ValueError, "雷达质量话题"):
            quality.evaluate(pages, deque(), 15, 15)
        reports[0] = (0, "前雷达没有新帧")
        with self.assertRaisesRegex(ValueError, "前雷达"):
            quality.evaluate(pages, reports, 15, 15)
        reports.append((16, [260, 660]))
        pages.extend([(15.5, (1031, [3700, 2200, 650], 700, "rev-1")),
                      (16, (1032, [3700, 2200, 650], 700, "rev-1"))])
        self.assertEqual(quality.evaluate(pages, reports, 15, 16)["lidar"]["front"]["hz"], 10.0)

    def test_lidar_report_checks_each_stream_and_filtered_points(self):
        streams = {role: {"frames": 10, "fresh": True, "clean": 7} for role in quality.ROLES}
        self.assertEqual(quality.lidar_frame({"streams": streams}), [10, 10])
        streams["rear"]["clean"] = 0
        with self.assertRaisesRegex(ValueError, "后雷达"):
            quality.lidar_frame({"streams": streams})


if __name__ == "__main__":
    unittest.main()
