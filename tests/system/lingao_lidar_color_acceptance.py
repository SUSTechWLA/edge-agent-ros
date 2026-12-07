"""Independently match stamped ROS raw returns, depth, intrinsics and pixels against colored XYZRGB."""
import argparse
import collections
import hashlib
import json
import math
from pathlib import Path
import struct
import time

from perception.slam_gnss_bridge import D435_NOMINAL_EXTRINSIC, FRONT_MID360_EXTRINSIC, REAR_MID360_EXTRINSIC


def check_frame(sample):
    rgb, depth, info, front, rear, painted = (sample[k] for k in ("rgb", "depth", "info", "front", "rear", "painted"))
    assert rgb.encoding == "rgb8" and depth.encoding == "16UC1"
    assert rgb.width == depth.width == info.width and rgb.height == depth.height == info.height
    assert rgb.header.frame_id == depth.header.frame_id == info.header.frame_id == "camera_color_optical_frame"
    assert front.header.frame_id == "front_mid360" and rear.header.frame_id == "rear_mid360"
    assert painted.header.frame_id == "base_foot"
    expected = set()
    counts = collections.Counter()
    expected_by_source = [0,0]
    ox, oy, oz = D435_NOMINAL_EXTRINSIC["xyz_m"]
    fx, fy, cx, cy = info.k[0], info.k[4], info.k[2], info.k[5]
    max_difference = 0.0
    for src_id, (raw, mount) in enumerate(((front,FRONT_MID360_EXTRINSIC), (rear,REAR_MID360_EXTRINSIC))):
        tx,ty,tz = mount["xyz_m"]
        _, pitch, yaw = mount["rpy_rad"]
        cp, sp, cyaw, syaw = math.cos(pitch), math.sin(pitch), math.cos(yaw), math.sin(yaw)
        assert raw.point_step == 12 and len(raw.data) == raw.width * 12
        for x,y,z in struct.iter_unpack("<fff", raw.data):
            counts["raw"] += 1
            rx = cp*x + sp*z
            bx, by, bz = cyaw*rx-syaw*y+tx, syaw*rx+cyaw*y+ty, -sp*x+cp*z+tz
            axial = bx-ox
            if axial < .12:
                counts["outside_view"] += 1
                continue
            u,v = round(cx - fx*(by-oy)/axial), round(cy - fy*(bz-oz)/axial)
            if not (0 <= u < rgb.width and 0 <= v < rgb.height):
                counts["outside_view"] += 1
                continue
            camera_z = struct.unpack_from("<H", depth.data, v*depth.step + 2*u)[0] * .001
            if not camera_z or abs(camera_z - axial) > .012 + .005*camera_z:
                counts["depth_mismatch"] += 1
                continue
            max_difference = max(max_difference, abs(camera_z - axial))
            pix = v*rgb.step + 3*u
            r,g,b = rgb.data[pix:pix+3]
            # Use independently transformed XYZ with the precision of its actual wire message.
            # The source can produce a different sign for extremely small near-zero components.
            xyz32 = struct.unpack("<fff", struct.pack("<fff", bx, by, bz))
            expected.add((src_id, *(round(a,5) for a in xyz32), u,v, r,g,b))
            expected_by_source[src_id] += 1
    actual = set()
    color_values = set()
    offsets = {field.name:field.offset for field in painted.fields}
    for offset in range(0,len(painted.data),painted.point_step):
        coords = [round(struct.unpack_from("<f",painted.data,offset+offsets[k])[0],5) for k in ("x","y","z")]
        src = painted.data[offset+offsets["lidar_id"]]
        val = struct.unpack_from("<I",painted.data,offset+offsets["rgb"])[0]
        u,v = [struct.unpack_from("<H",painted.data,offset+offsets[k])[0] for k in ("u","v")]
        color_values.add(val)
        actual.add((src, *coords, u,v, (val>>16)&255, (val>>8)&255, val&255))
    assert actual == expected, (len(actual),len(expected),list(actual-expected)[:3],list(expected-actual)[:3])
    assert counts["outside_view"] > 0 and counts["depth_mismatch"] > 0 and min(expected_by_source) > 0
    assert len(actual) >= 500 and len(color_values) >= 5
    return dict(sensor_stamp=info.header.stamp.sec + info.header.stamp.nanosec*1e-9,
                rgb_image_px=[rgb.width,rgb.height], rgb_image_sha256=hashlib.sha256(rgb.data).hexdigest(),
                raw_by_source=[front.width,rear.width], painted_by_source=expected_by_source,
                distinct_rgb_colors=len(color_values), max_depth_residual_mm=round(1000*max_difference,3),
                geometry_and_rgb_verified=len(actual), counts=counts)


def main():
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import CameraInfo, Image, PointCloud2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    topics = {
        "front":("/livox/lidar_192_168_123_210",PointCloud2), "rear":("/livox/lidar_192_168_123_211",PointCloud2),
        "rgb":("/camera/camera/color/image_raw",Image), "depth":("/camera/camera/aligned_depth_to_color/image_raw",Image),
        "info":("/camera/camera/color/camera_info",CameraInfo), "painted":("/edge/sim/colored_lidar/points",PointCloud2)}
    rclpy.init()
    node = Node("desktop_monitor_color_witness")
    frames = {}
    def record(key, msg):
        stamp = msg.header.stamp.sec * 1_000_000_000 + msg.header.stamp.nanosec
        frames.setdefault(stamp,{})[key] = msg
        while len(frames) > 12:
            del frames[min(frames)]
    try:
        for key,(topic,cls) in topics.items():
            node.create_subscription(cls, topic, lambda msg, k=key: record(k,msg), qos_profile_sensor_data)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            rclpy.spin_once(node,timeout_sec=.2)
            synchronized = next((f for f in frames.values() if f.keys() == topics.keys()), None)
            if synchronized:
                result = dict(passed=True, source="simulated stockroom, independent ROS 2 DDS subscriber",
                              topics={k:v[0] for k,v in topics.items()}, **check_frame(synchronized))
                output = json.dumps(result,ensure_ascii=False,indent=2)
                if args.out:
                    args.out.write_text(output + "\n",encoding="utf-8")
                print(output)
                return
        raise TimeoutError("No complete stamp matched six observed topics")
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
