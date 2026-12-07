"""Real-robot-matched simulation twin for LingAo 4WD + Jetson Orin NX (SDD-071).

Mirrors the exact real hardware topology observed on Vehicle-1 (ROS_DOMAIN_ID=61):
  - Chassis kinematics & odometry: /cmd_vel_safe (or /cmd_vel) -> /lingao/odom (base_foot)
  - IMU & Battery: /lingao/imu/onboard_imu, /lingao/battery_state
  - Dual asymmetric DJI Mid-360 3D PointCloud2:
      /livox/lidar_192_168_123_210 (+40 deg pitch)
      /livox/lidar_192_168_123_211 (180 deg yaw)
  - Intel RealSense D435 RGB + 16UC1 aligned depth:
      /camera/camera/color/image_raw
      /camera/camera/aligned_depth_to_color/image_raw
  - Single-antenna GPS-RTK: /rtk/gngga

Scene geometry matches the real complex lab/corridor environment:
  - Near obstacle box/desk at front-left/center (~0.33 - 0.40 m)
  - Open navigable corridor on front-right (~1.60 - 2.80 m)
  - Surrounding room walls so turning the rover dynamically shifts RGB, Depth, LiDAR & Local Map.
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import time
from typing import Iterable

from edge_contracts.gnss_enu import format_gngga

# Axis-aligned 3D obstacle boxes in world odom frame:
# (xmin, ymin, xmax, ymax, r, g, b, z_top_m)
DEFAULT_OBSTACLES: tuple[tuple[float, float, float, float, int, int, int, float], ...] = (
    # Near equipment crate on front-left & front-center (~0.33 - 0.43 m ahead, 0.62 m tall)
    (0.54, 0.09, 0.88, 0.72, 224, 98, 70, 0.62),
    # Left lab workbench (~0.33 m on left flank, 0.84 m tall)
    (-0.80, 0.42, 1.80, 0.78, 182, 150, 96, 0.84),
    # Far right structural column (leaving front-right 1.6 - 2.6 m corridor wide open, 1.45 m tall)
    (1.85, -1.35, 2.35, -0.75, 86, 176, 158, 1.45),
    # Surrounding lab walls (1.55 m scanned height)
    (-2.20, -2.10, 3.20, -1.95, 76, 112, 120, 1.55),
    (-2.20, 1.85, 3.20, 2.00, 76, 112, 120, 1.55),
    (-2.20, -2.10, -2.05, 2.00, 76, 112, 120, 1.55),
    (3.05, -2.10, 3.20, 2.00, 76, 112, 120, 1.55),
)


def raycast_2d_with_height(
    ox: float,
    oy: float,
    angle_rad: float,
    obstacles: Iterable[tuple[float, ...]] = DEFAULT_OBSTACLES,
    max_dist: float = 6.0,
) -> tuple[float, tuple[int, int, int], float]:
    """Return (hit_distance_m, rgb_color, obstacle_height_m) for a horizontal ray in world coordinates."""
    dx = math.cos(angle_rad)
    dy = math.sin(angle_rad)
    best_t = max_dist
    best_rgb = (54, 88, 96)
    best_h = 1.20
    for box in obstacles:
        x0, y0, x1, y1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
        r, g, b = int(box[4]), int(box[5]), int(box[6])
        z_top = float(box[7]) if len(box) >= 8 else 1.10
        t_min = 0.0
        t_max = best_t
        hit = True
        for orig, d, lo, hi in ((ox, dx, x0, x1), (oy, dy, y0, y1)):
            if abs(d) < 1e-9:
                if orig < lo or orig > hi:
                    hit = False
                    break
            else:
                t1 = (lo - orig) / d
                t2 = (hi - orig) / d
                if t1 > t2:
                    t1, t2 = t2, t1
                t_min = max(t_min, t1)
                t_max = min(t_max, t2)
                if t_min > t_max:
                    hit = False
                    break
        if hit and 0.05 <= t_min < best_t:
            best_t = t_min
            best_rgb = (r, g, b)
            best_h = z_top
    return best_t, best_rgb, best_h


def raycast_2d(
    ox: float,
    oy: float,
    angle_rad: float,
    obstacles: Iterable[tuple[float, ...]] = DEFAULT_OBSTACLES,
    max_dist: float = 6.0,
) -> tuple[float, tuple[int, int, int]]:
    """Return (hit_distance_m, rgb_color) for a horizontal ray in world coordinates."""
    dist, rgb, _ = raycast_2d_with_height(ox, oy, angle_rad, obstacles=obstacles, max_dist=max_dist)
    return dist, rgb


def render_d435_rgbd(
    rx: float,
    ry: float,
    ryaw: float,
    *,
    width: int = 160,
    height: int = 120,
    hfov_rad: float = math.radians(86.0),
) -> tuple[bytes, bytes]:
    """Synthesize matching RGB24 and 16UC1 aligned depth buffers from the D435 mount."""
    cam_x = rx + math.cos(ryaw) * 0.225
    cam_y = ry + math.sin(ryaw) * 0.225
    rgb = bytearray(width * height * 3)
    depth = bytearray(width * height * 2)

    col_hits = []
    for x in range(width):
        rel_ang = -((x / max(1, width - 1)) - 0.5) * hfov_rad
        dist, base_rgb = raycast_2d(cam_x, cam_y, ryaw + rel_ang)
        perp = max(0.15, dist * math.cos(rel_ang))
        col_hits.append((perp, base_rgb))

    half_h = height * 0.5
    for y in range(height):
        for x in range(width):
            perp, (br, bg, bb) = col_hits[x]
            wall_half_px = min(half_h * 1.4, (0.34 / perp) * height)
            p_rgb = (y * width + x) * 3
            p_dep = (y * width + x) * 2
            if abs(y - half_h) <= wall_half_px:
                shade = max(0.35, min(1.0, 1.18 - perp * 0.22))
                rgb[p_rgb] = int(br * shade)
                rgb[p_rgb + 1] = int(bg * shade)
                rgb[p_rgb + 2] = int(bb * shade)
                mm = int(min(6000, max(160, round(perp * 1000.0))))
            elif y < half_h:
                # Ceiling gradient
                rgb[p_rgb], rgb[p_rgb + 1], rgb[p_rgb + 2] = (28, 49, 54)
                mm = 4800
            else:
                # Realistic camera height h=0.165m with fy ~ 0.9*height -> floor_d = 0.165 * 0.9 * height / (y - half_h)
                floor_d = min(5.5, max(0.55, (0.165 * 0.92 * height) / max(1.0, y - half_h)))
                checker = ((int((cam_x + floor_d) * 3) + int(x / 16)) & 1) * 14
                rgb[p_rgb] = 48 + checker
                rgb[p_rgb + 1] = 74 + checker
                rgb[p_rgb + 2] = 72 + checker
                mm = int(round(min(perp, floor_d) * 1000.0))
            struct.pack_into("<H", depth, p_dep, mm)

    return bytes(rgb), bytes(depth)


def pack_xyz_pointcloud2_payload(points_xyz: Iterable[tuple[float, float, float]]) -> tuple[bytes, int]:
    buf = bytearray()
    count = 0
    for x, y, z in points_xyz:
        buf.extend(struct.pack("<fff", float(x), float(y), float(z)))
        count += 1
    return bytes(buf), count


def raycast_3d_scene(
    ox: float,
    oy: float,
    oz: float,
    dx: float,
    dy: float,
    dz: float,
    obstacles: Iterable[tuple[float, ...]] = DEFAULT_OBSTACLES,
    max_dist: float = 9.5,
    ceiling_z: float = 2.65,
) -> float | None:
    """Return 3D ray hit distance against floor (Z=0), ceiling, and 3D obstacle boxes (side & top faces)."""
    best_t = max_dist
    hit_any = False

    if dz < -1e-4 and oz > 0.0:
        t_floor = -oz / dz
        if 0.16 <= t_floor < best_t:
            best_t = t_floor
            hit_any = True
    elif dz > 1e-4 and oz < ceiling_z:
        t_ceil = (ceiling_z - oz) / dz
        if 0.20 <= t_ceil < best_t:
            best_t = t_ceil
            hit_any = True

    for box in obstacles:
        x0, y0, x1, y1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
        z_top = float(box[7]) if len(box) >= 8 else 1.10
        t_min = 0.0
        t_max = best_t
        ok = True
        for orig, d, lo, hi in ((ox, dx, x0, x1), (oy, dy, y0, y1), (oz, dz, 0.0, z_top)):
            if abs(d) < 1e-9:
                if orig < lo or orig > hi:
                    ok = False
                    break
            else:
                t1 = (lo - orig) / d
                t2 = (hi - orig) / d
                if t1 > t2:
                    t1, t2 = t2, t1
                if t1 > t_min:
                    t_min = t1
                if t2 < t_max:
                    t_max = t2
                if t_min > t_max:
                    ok = False
                    break
        if ok and 0.10 <= t_min < best_t:
            best_t = t_min
            hit_any = True

    return best_t if hit_any else None


def synthesize_mid360_sensor_points(
    rx: float,
    ry: float,
    ryaw: float,
    *,
    is_rear: bool = False,
    num_az: int = 180,
    num_el: int = 20,
    phase_rad: float = 0.0,
) -> list[tuple[float, float, float]]:
    """Generate 3D points in the Mid-360 sensor frame using true 360x59 deg (-7..+52 deg) 3D rosette raycasting."""
    if is_rear:
        mx, my, mz, pitch, myaw = -0.170, 0.110, 0.250, 0.0, math.pi
    else:
        mx, my, mz, pitch, myaw = 0.215, 0.000, 0.200, 0.6977, 0.0

    cr_y, sr_y = math.cos(ryaw), math.sin(ryaw)
    sx = rx + cr_y * mx - sr_y * my
    sy = ry + sr_y * mx + cr_y * my

    cp, sp = math.cos(pitch), math.sin(pitch)
    cm, sm = math.cos(myaw), math.sin(myaw)

    pts: list[tuple[float, float, float]] = []
    golden = 0.6180339887498949
    for r_idx in range(num_el):
        el_s = math.radians(-7.0 + 59.0 * (r_idx + 0.5) / max(1, num_el))
        cel, sel = math.cos(el_s), math.sin(el_s)
        for i in range(num_az):
            az_s = -math.pi + (2.0 * math.pi * ((i + r_idx * golden) % num_az)) / max(1, num_az) + phase_rad
            # Unit ray in Mid-360 sensor frame
            ux = cel * math.cos(az_s)
            uy = cel * math.sin(az_s)
            uz = sel

            # Transform unit direction to robot base_link: R_z(myaw) @ R_y(pitch) @ u_s
            x1 = cp * ux + sp * uz
            z1 = -sp * ux + cp * uz
            dbx = cm * x1 - sm * uy
            dby = sm * x1 + cm * uy
            dbz = z1

            # Self-occlusion mask: skip rays intercepted by LingAo's own deck/body
            if dbz < -0.05:
                t_deck = (0.19 - mz) / dbz
                if 0.02 < t_deck < 0.45:
                    hx = mx + dbx * t_deck
                    hy = my + dby * t_deck
                    if -0.25 <= hx <= 0.25 and -0.16 <= hy <= 0.16:
                        continue
            if is_rear and dbx > 0.25 and dbz < 0.12:
                continue

            # Rotate direction into world odom frame and 3D-raycast floor + boxes + ceiling
            dwx = cr_y * dbx - sr_y * dby
            dwy = sr_y * dbx + cr_y * dby
            hit_t = raycast_3d_scene(sx, sy, mz, dwx, dwy, dbz, max_dist=8.5)
            if hit_t is not None:
                pts.append((hit_t * ux, hit_t * uy, hit_t * uz))
    return pts


def run_sim_twin(argv: list[str] | None = None, *, scene_factory=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initial-x", type=float, default=0.0)
    parser.add_argument("--initial-y", type=float, default=0.0)
    parser.add_argument("--initial-yaw-deg", type=float, default=15.9)
    parser.add_argument("--disable-lidars", action="store_true", help="Test D435-only fallback mode.")
    args = parser.parse_args(argv)

    import rclpy
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import Odometry
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import BatteryState, Image, Imu, PointCloud2, PointField
    from std_msgs.msg import String

    class LingAoRealTwinNode(Node):
        def __init__(self) -> None:
            super().__init__("lingao_real_twin")
            self.x = float(args.initial_x)
            self.y = float(args.initial_y)
            self.yaw = math.radians(float(args.initial_yaw_deg))
            self.vx = 0.0
            self.wz = 0.0
            self.last_cmd_mono = 0.0
            self.last_step_mono = time.monotonic()
            self.scene = scene_factory(self) if scene_factory is not None else None

            self.odom_pub = self.create_publisher(Odometry, "/lingao/odom", 10)
            self.imu_pub = self.create_publisher(Imu, "/lingao/imu/onboard_imu", qos_profile_sensor_data)
            self.bat_pub = self.create_publisher(BatteryState, "/lingao/battery_state", 10)
            self.rtk_pub = self.create_publisher(String, "/rtk/gngga", 10)
            self.rgb_pub = self.create_publisher(Image, "/camera/camera/color/image_raw", qos_profile_sensor_data)
            self.dep_pub = self.create_publisher(
                Image, "/camera/camera/aligned_depth_to_color/image_raw", qos_profile_sensor_data
            )
            self.front_pub = (
                None
                if args.disable_lidars
                else self.create_publisher(PointCloud2, "/livox/lidar_192_168_123_210", qos_profile_sensor_data)
            )
            self.rear_pub = (
                None
                if args.disable_lidars
                else self.create_publisher(PointCloud2, "/livox/lidar_192_168_123_211", qos_profile_sensor_data)
            )

            self.create_subscription(Twist, "/cmd_vel_safe", self.on_cmd, 10)
            self.create_subscription(Twist, "/cmd_vel", self.on_cmd, 10)
            self.create_timer(0.05, self.step_kinematics)
            self.create_timer(0.20, self.publish_rgbd_and_lidars)
            self.create_timer(1.00, self.publish_rtk_and_battery)

        def _stamp(self):
            ns = time.time_ns()
            msg = Odometry().header.stamp
            msg.sec = int(ns // 1_000_000_000)
            msg.nanosec = int(ns % 1_000_000_000)
            return msg

        def on_cmd(self, msg: Twist) -> None:
            self.vx = max(-0.25, min(0.85, float(msg.linear.x)))
            self.wz = max(-1.80, min(1.80, float(msg.angular.z)))
            self.last_cmd_mono = time.monotonic()

        def step_kinematics(self) -> None:
            now = time.monotonic()
            dt = min(0.1, max(0.001, now - self.last_step_mono))
            self.last_step_mono = now
            if now - self.last_cmd_mono > 0.35:
                self.vx = 0.0
                self.wz = 0.0
            self.x += self.vx * math.cos(self.yaw) * dt
            self.y += self.vx * math.sin(self.yaw) * dt
            self.yaw = math.atan2(math.sin(self.yaw + self.wz * dt), math.cos(self.yaw + self.wz * dt))

            st = self._stamp()
            if self.scene is not None:
                self.scene.clock(st)
            odom = Odometry()
            odom.header.stamp = st
            odom.header.frame_id = "odom"
            odom.child_frame_id = "base_foot"
            odom.pose.pose.position.x = self.x
            odom.pose.pose.position.y = self.y
            odom.pose.pose.orientation.z = math.sin(0.5 * self.yaw)
            odom.pose.pose.orientation.w = math.cos(0.5 * self.yaw)
            odom.twist.twist.linear.x = self.vx
            odom.twist.twist.angular.z = self.wz
            self.odom_pub.publish(odom)

            imu = Imu()
            imu.header.stamp = st
            imu.header.frame_id = "livox_frame"
            imu.orientation = odom.pose.pose.orientation
            imu.angular_velocity.z = self.wz
            imu.linear_acceleration.z = 9.81
            self.imu_pub.publish(imu)

        def _make_cloud(self, frame_id: str, pts: list[tuple[float, float, float]], stamp) -> PointCloud2:
            raw, n = pack_xyz_pointcloud2_payload(pts)
            pc = PointCloud2()
            pc.header.stamp = stamp
            pc.header.frame_id = frame_id
            pc.height = 1
            pc.width = n
            pc.fields = [
                PointField(name="x", offset=0, datatype=PointField.FLOAT32, count=1),
                PointField(name="y", offset=4, datatype=PointField.FLOAT32, count=1),
                PointField(name="z", offset=8, datatype=PointField.FLOAT32, count=1),
            ]
            pc.is_bigendian = False
            pc.point_step = 12
            pc.row_step = 12 * n
            pc.is_dense = True
            pc.data = raw
            return pc

        def publish_rgbd_and_lidars(self) -> None:
            st = self._stamp()
            if self.scene is not None:
                self.scene.clock(st)
            w, h = 160, 120
            if self.scene is not None:
                w, h, rgb_bytes, dep_bytes = self.scene.images(self.x, self.y, self.yaw)
            else:
                rgb_bytes, dep_bytes = render_d435_rgbd(self.x, self.y, self.yaw, width=w, height=h)

            rgb_msg = Image()
            rgb_msg.header.stamp = st
            rgb_msg.header.frame_id = "camera_color_optical_frame"
            rgb_msg.width = w
            rgb_msg.height = h
            rgb_msg.encoding = "rgb8"
            rgb_msg.step = w * 3
            rgb_msg.data = rgb_bytes
            self.rgb_pub.publish(rgb_msg)

            dep_msg = Image()
            dep_msg.header.stamp = st
            dep_msg.header.frame_id = "camera_color_optical_frame"
            dep_msg.width = w
            dep_msg.height = h
            dep_msg.encoding = "16UC1"
            dep_msg.step = w * 2
            dep_msg.data = dep_bytes
            self.dep_pub.publish(dep_msg)

            get_points = self.scene.lidar_points if self.scene is not None else synthesize_mid360_sensor_points
            measured = []
            for publisher, frame_id, is_rear in ((self.front_pub, "front_mid360", False),
                                                 (self.rear_pub, "rear_mid360", True)):
                points = get_points(self.x, self.y, self.yaw, is_rear=is_rear) if publisher is not None else []
                measured.append(points)
                if publisher is not None:
                    publisher.publish(self._make_cloud(frame_id, points, st))
            if self.scene is not None:
                self.scene.publish(st, rgb_bytes, dep_bytes, measured, (self.x, self.y, self.yaw))

        def publish_rtk_and_battery(self) -> None:
            bat = BatteryState()
            bat.header.stamp = self._stamp()
            bat.voltage = 25.4
            bat.current = -1.6
            bat.percentage = 0.88
            bat.present = True
            self.bat_pub.publish(bat)

            gga = format_gngga(22.598820, 113.998410, 18.5, fix_quality=4, satellites=19, hdop=0.72)
            rtk_msg = String()
            rtk_msg.data = json.dumps({"gngga": gga, "lla": [22.598820, 113.998410, 18.5]})
            self.rtk_pub.publish(rtk_msg)

    rclpy.init()
    node = LingAoRealTwinNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    run_sim_twin()
