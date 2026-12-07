"""ROS simulation station for inspecting measured Mid-360 geometry projected into a color image."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
import struct

import numpy as np

from perception.sim_lingao_twin import DEFAULT_OBSTACLES, run_sim_twin, synthesize_mid360_sensor_points
from perception.slam_gnss_bridge import D435_NOMINAL_EXTRINSIC, FRONT_MID360_EXTRINSIC, REAR_MID360_EXTRINSIC


WIDTH, HEIGHT = 320, 240
CX, CY = (WIDTH - 1) / 2, (HEIGHT - 1) / 2
FX = WIDTH / (2 * math.tan(D435_NOMINAL_EXTRINSIC["hfov_rad"] / 2))
FY = HEIGHT / (2 * math.tan(D435_NOMINAL_EXTRINSIC["vfov_rad"] / 2))
CAMERA = np.array(D435_NOMINAL_EXTRINSIC["xyz_m"])
COLOR_TOPIC = "/edge/sim/colored_lidar/points"
RECORD = struct.Struct("<fffIBHH")


@lru_cache(maxsize=1)
def render_camera(rx, ry, yaw):
    """Axial depth and RGB from one pinhole, using the actual boxes/floor/ceiling hit by the lidars."""
    v, u = np.mgrid[:HEIGHT, :WIDTH]
    left = (CX - u) / FX
    up = (CY - v) / FY
    c, s = math.cos(yaw), math.sin(yaw)
    origin = (rx + c*CAMERA[0] - s*CAMERA[1], ry + s*CAMERA[0] + c*CAMERA[1], CAMERA[2])
    direction = (c - s*left, s + c*left, up)
    with np.errstate(divide="ignore", invalid="ignore"):
        depth = np.where(up < 0, -origin[2]/up, (2.65-origin[2])/up)
        material = np.where(up < 0, -1, -2)
        for i, (x0, y0, x1, y1, _, _, _, height) in enumerate(DEFAULT_OBSTACLES):
            near = np.full_like(depth, 0.0)
            far = np.full_like(depth, 8.5)
            for pos, ray, lo, hi in zip(origin, direction, (x0, y0, 0), (x1, y1, height)):
                a, b = (lo-pos)/ray, (hi-pos)/ray
                parallel = np.abs(ray) < 1e-12
                near = np.maximum(near, np.where(parallel, -np.inf, np.minimum(a,b)))
                far = np.minimum(far, np.where(parallel, np.inf if lo <= pos <= hi else -np.inf, np.maximum(a,b)))
            hit = (near >= .10) & (near <= far) & (near < depth)
            depth[hit] = near[hit]
            material[hit] = i
    valid = np.isfinite(depth) & (depth >= .12) & (depth <= 8.5)
    depth = np.where(valid, depth, 0)
    wx, wy, wz = [start + ray*depth for start, ray in zip(origin, direction)]
    rgb = np.full((HEIGHT, WIDTH, 3), (163, 180, 185), dtype=np.uint8)
    floor = material == -1
    rgb[floor] = (125, 137, 145)
    seams = (np.abs(np.remainder(wx + .01, .5)) < .018) | (np.abs(np.remainder(wy + .01, .5)) < .018)
    rgb[floor & seams] = (82, 93, 99)
    for i, obstacle in enumerate(DEFAULT_OBSTACLES):
        surface = material == i
        rgb[surface] = obstacle[4:7]
        if i >= 3:
            rgb[surface] = (183, 195, 191)
            rgb[surface & (wz > .82) & (wz < .93)] = (48, 119, 114)
        if i == 0:
            # Painted equipment case, with a white band and dark bottom edge.
            rgb[surface] = (224, 91, 57)
            rgb[surface & (wz > .37) & (wz < .44)] = (242, 233, 203)
            rgb[surface & (wz < .065)] = (70, 65, 61)
        rgb[surface & (np.abs(wz - obstacle[7]) < 1e-3)] = np.minimum(255, np.array(obstacle[4:7]) + 25)
    rgb[~valid] = (25, 40, 48)
    return WIDTH, HEIGHT, rgb.tobytes(), np.rint(depth*1000).astype("<u2").tobytes()


@lru_cache(maxsize=2)
def lidar_points(x, y, yaw, *, is_rear):
    return synthesize_mid360_sensor_points(x, y, yaw, is_rear=is_rear, num_az=380, num_el=42)


def to_body(points, mount):
    native = np.asarray(points, dtype="<f4").reshape(-1, 3).astype(float)
    _, pitch, yaw = mount["rpy_rad"]
    cp, sp, cy, sy = math.cos(pitch), math.sin(pitch), math.cos(yaw), math.sin(yaw)
    rotation = np.array([[cy*cp, -sy, cy*sp], [sy*cp, cy, sy*sp], [-sp, 0, cp]])
    return native @ rotation.T + mount["xyz_m"]


def project_pixels(body, rgb, depth):
    """Return indices and source pixels only when camera depth agrees with the original point."""
    forward, left, up = (body-CAMERA).T
    indices = np.flatnonzero(np.isfinite(body).all(axis=1) & (forward >= .12))
    u = np.rint(CX - FX*left[indices]/forward[indices]).astype(int)
    v = np.rint(CY - FY*up[indices]/forward[indices]).astype(int)
    visible = (u >= 0) & (u < WIDTH) & (v >= 0) & (v < HEIGHT)
    indices, u, v = indices[visible], u[visible], v[visible]
    image_z = depth[v, u].astype(float) / 1000
    visible = (image_z > 0) & (np.abs(forward[indices]-image_z) <= .012 + image_z*.005)
    indices, u, v = indices[visible], u[visible], v[visible]
    return indices, u, v, rgb[v, u]


class ColorProjectionStation:
    images = staticmethod(render_camera)
    lidar_points = staticmethod(lidar_points)

    def __init__(self, node):
        from sensor_msgs.msg import CameraInfo, PointCloud2
        from std_msgs.msg import String
        from rosgraph_msgs.msg import Clock
        from rclpy.qos import qos_profile_sensor_data
        self.cloud_pub = node.create_publisher(PointCloud2, COLOR_TOPIC, qos_profile_sensor_data)
        self.info_pub = node.create_publisher(CameraInfo, "/camera/camera/color/camera_info", qos_profile_sensor_data)
        self.clock_pub = node.create_publisher(Clock, "/clock", qos_profile_sensor_data)
        self.label_pub = node.create_publisher(String, "/sdd058/semantic/observation", qos_profile_sensor_data)
        self.scene_pub = node.create_publisher(String, "/edge/semantic_map", 10)
        self.last_label_s = 0.0
        scene_core = {
            "schema_version": 1,
            "id": "lingao-lab-corridor",
            "revision": "1.0",
            "frame": "odom",
            "source": "lingao_lab_prior",
            "current_zone": "lab_corridor",
            "zones": [
                {"id": "lab_corridor", "label": "实验走廊区", "kind": "indoor", "bounds": [-2.15, -2.05, 3.15, 1.95]},
            ],
            "features": [
                {"id": "right_column", "label": "右侧立柱", "kind": "landmark", "xy": [2.10, -1.05], "size": [0.50, 0.60]},
            ],
            "nodes": [
                {"id": "corridor_pass", "label": "右侧通行口", "xy": [1.55, -0.45], "accessible": True},
            ],
            "edges": [],
        }
        digest = hashlib.sha256(json.dumps(scene_core, sort_keys=True).encode()).hexdigest()
        self.scene_json = json.dumps({**scene_core, "digest": digest}, ensure_ascii=False)

    def clock(self, stamp):
        from rosgraph_msgs.msg import Clock
        self.clock_pub.publish(Clock(clock=stamp))

    def publish(self, stamp, rgb_bytes, depth_bytes, clouds, pose):
        from sensor_msgs.msg import CameraInfo, PointCloud2, PointField
        from std_msgs.msg import Header, String
        info = CameraInfo(header=Header(stamp=stamp, frame_id="camera_color_optical_frame"),
                          height=HEIGHT, width=WIDTH, distortion_model="plumb_bob",
                          k=[FX, 0., CX, 0., FY, CY, 0., 0., 1.])
        self.info_pub.publish(info)
        rgb = np.frombuffer(rgb_bytes, dtype=np.uint8).reshape(HEIGHT, WIDTH, 3)
        depth = np.frombuffer(depth_bytes, dtype="<u2").reshape(HEIGHT, WIDTH)
        packed = bytearray()
        orange_pts = []
        bench_pts = []
        for source_id, (points, mount) in enumerate(zip(clouds, (FRONT_MID360_EXTRINSIC, REAR_MID360_EXTRINSIC))):
            body = to_body(points, mount)
            indices, us, vs, pixel_colors = project_pixels(body, rgb, depth)
            for pt, u, v, color in zip(body[indices], us, vs, pixel_colors):
                r, g, b = map(int, color)
                packed.extend(RECORD.pack(*pt, (r << 16) | (g << 8) | b, source_id, u, v))
                if r >= 195 and g < 110 and b < 80:
                    orange_pts.append(pt)
                elif 125 <= r <= 195 and 100 <= g <= 165 and 60 <= b <= 115 and pt[1] > 0.25:
                    bench_pts.append(pt)
        fields = [PointField(name=name, offset=offset, datatype=typ, count=1)
                  for name, offset, typ in (("x",0,7), ("y",4,7), ("z",8,7), ("rgb",12,6),
                                            ("lidar_id",16,2), ("u",17,4), ("v",19,4))]
        count = len(packed) // RECORD.size
        self.cloud_pub.publish(PointCloud2(header=Header(stamp=stamp, frame_id="base_foot"), height=1, width=count,
                                          fields=fields, point_step=RECORD.size, row_step=len(packed),
                                          data=bytes(packed), is_dense=True))
        now = stamp.sec + stamp.nanosec*1e-9
        if now - self.last_label_s >= 1.:
            self.last_label_s = now
            self.scene_pub.publish(String(data=self.scene_json))
            obs_stamp = max(0.001, now - 0.12)
            x, y, yaw = pose
            c, s = math.cos(yaw), math.sin(yaw)
            for tag, pts, src_id in (
                ("橙色器材箱", orange_pts, "sim_rgb_lidar_orange_marker"),
                ("左侧实验台", bench_pts, "sim_rgb_lidar_workbench_marker"),
            ):
                if len(pts) < 8:
                    continue
                cx, cy, _ = np.median(pts, axis=0)
                digest = hashlib.sha256(
                    tag.encode() + rgb_bytes + packed + struct.pack("<qI", stamp.sec, stamp.nanosec)
                ).hexdigest()
                row = dict(frame="odom", label=tag, source_id=src_id,
                           source_kind="sim_color_marker", stamp_s=obs_stamp, confidence=0.96 if tag == "左侧实验台" else 1.0,
                           pose=[x, y, yaw], point=[x + c * cx - s * cy, y + s * cx + c * cy], evidence_ref=digest)
                self.label_pub.publish(String(data=json.dumps(row, ensure_ascii=False)))


if __name__ == "__main__":
    run_sim_twin(scene_factory=ColorProjectionStation)
