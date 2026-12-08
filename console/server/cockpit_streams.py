"""Bounded in-memory live sensor preview & records fallback for Digital-Twin Cockpit (SDD-071).

Keeps ``console`` strictly within ``stdlib + edge_contracts + ROS`` package boundaries
with zero external image libraries (pure-Python RGB24/BMP & Depth downsamplers).
"""
from __future__ import annotations

import base64
from collections import deque
from datetime import datetime, timezone
import json
import math
import os
import struct
import threading
import time
from typing import Any

from edge_contracts.calibration_registry import (
    DEFAULT_ACTIVE_CALIBRATION_PATH,
    DEFAULT_RECALIBRATION_INTERVAL_DAYS,
    evaluate_calibration_lifecycle,
    load_active_calibration,
    normalize_camera_intrinsics,
    project_calibrated_lidar_to_rgb,
)
from edge_contracts.gnss_enu import parse_rtk_gngga_json
from edge_contracts.mid360_filter import LIVOX_NOISE_TAG_MASK, is_clean_livox_tag
from edge_contracts.spatial_facts import rotation
if __package__:
    from .cockpit_semantics import SemanticObservations
    from .cockpit_shm import (
        CppVizShmReader,
        _coprime_select,
        _in_forward_target_corridor,
        _voxel_hash_select,
        backproject_depth_points_3d,
        build_live_records_fallback,
        downsample_depth_image,
        downsample_rgb_image,
        encode_points_3d_i16_b64,
        encode_rgb24_bmp_base64,
        encode_tagged_points_3d_i16_b64,
        prefer_cpp_data_plane,
        registered_cloud_preview,
        stratified_downsample_3d,
        summarize_pointcloud_polar,
    )
    from .cockpit_state_cache import PerimeterSectorCache
else:
    from cockpit_semantics import SemanticObservations
    from cockpit_shm import (
        CppVizShmReader,
        _coprime_select,
        _in_forward_target_corridor,
        _voxel_hash_select,
        backproject_depth_points_3d,
        build_live_records_fallback,
        downsample_depth_image,
        downsample_rgb_image,
        encode_points_3d_i16_b64,
        encode_rgb24_bmp_base64,
        encode_tagged_points_3d_i16_b64,
        prefer_cpp_data_plane,
        registered_cloud_preview,
        stratified_downsample_3d,
        summarize_pointcloud_polar,
    )
    from cockpit_state_cache import PerimeterSectorCache

try:
    import numpy as _np
except ImportError:  # pragma: no cover - pure-stdlib host environments
    _np = None

VALID_SENSORS = frozenset({"d435", "front_mid360", "rear_mid360", "rtk", "imu", "chassis", "scene3d"})
RGBD_CLOUD_TTL_S = 2.5


class CockpitStreamHub:
    """Thread-safe sidecar attached to Observer for live RGB/Depth/LiDAR/RTK/Battery HUD streams."""

    def __init__(self, node: Any) -> None:
        self._node = node
        default_topic = ("/sdd058/semantic/observation" if getattr(node, "environment", "") == "simulation"
                         else "/edge/semantic/observation")
        self._semantics = SemanticObservations(os.environ.get("EDGE_SURVEY_SEMANTIC_TOPIC") or default_topic)
        self._lock = threading.RLock()
        self._rgb: dict[str, Any] | None = None
        self._rgb_topic = ""
        self._rgb_mono = 0.0
        self._depth: dict[str, Any] | None = None
        self._depth_topic = ""
        self._depth_mono = 0.0
        self._body_frame = getattr(node, "base_frame", os.getenv("EDGE_BASE_FRAME", "base_link"))
        self._registered_clouds = {}
        self._cloud_topics = {"rgbd_cloud": "", "colored_lidar_cloud": os.getenv("EDGE_COLORED_LIDAR_TOPIC", "")}
        self._color_image_topic = os.getenv("EDGE_LIDAR_COLOR_IMAGE_TOPIC", "")
        self._color_images = deque(maxlen=4)
        self._matched_lidar = None
        self._cloud_epoch = 0
        self._rgbd_tf = None
        self._rgbd_listener = None
        self._front_lidar: dict[str, Any] | None = None
        self._front_lidar_topic = os.environ.get("EDGE_FRONT_CLOUD_TOPIC", "/livox/lidar_192_168_123_210")
        self._front_lidar_mono = 0.0
        self._rear_lidar: dict[str, Any] | None = None
        self._rear_lidar_topic = os.environ.get("EDGE_REAR_CLOUD_TOPIC", "/livox/lidar_192_168_123_211")
        self._rear_lidar_mono = 0.0
        self._loc_status: dict[str, Any] | None = None
        self._loc_mono = 0.0
        self._lidar_quality: dict[str, Any] | None = None
        self._lidar_quality_mono = 0.0
        self._rtk: dict[str, Any] | None = None
        self._rtk_mono = 0.0
        self._battery: dict[str, Any] | None = None
        self._battery_mono = 0.0
        self._active_cal_path = os.environ.get("EDGE_ACTIVE_CALIBRATION_PATH", DEFAULT_ACTIVE_CALIBRATION_PATH)
        try:
            self._recal_interval_days = float(
                os.environ.get("EDGE_RECALIBRATION_INTERVAL_DAYS", str(DEFAULT_RECALIBRATION_INTERVAL_DAYS))
            )
        except ValueError:
            self._recal_interval_days = DEFAULT_RECALIBRATION_INTERVAL_DAYS
        self._active_cal: dict[str, Any] | None = None
        self._active_cal_stat: tuple[int, int] | None = None
        self._active_cal_check_mono = 0.0
        self._camera_info: dict[str, Any] | None = None
        self._camera_info_topic = ""
        self._rgb_raw: dict[str, Any] | None = None
        self._depth_raw: dict[str, Any] | None = None
        self._front_lidar_sensor: dict[str, Any] | None = None
        self._front_rosette_ring: deque[tuple[float, list[list[float]]]] = deque(maxlen=4)
        self._rear_rosette_ring: deque[tuple[float, list[list[float]]]] = deque(maxlen=4)
        self._front_static_voxels: dict[tuple[int, int, int], list[float]] = {}
        self._rear_static_voxels: dict[tuple[int, int, int], list[float]] = {}
        self._front_sensor_voxels: dict[tuple[int, int, int], list[float]] = {}
        self._front_static_frames = 0
        self._rear_static_frames = 0
        self._front_sensor_frames = 0
        self._front_stable_cache: list[list[float]] | None = None
        self._rear_stable_cache: list[list[float]] | None = None
        self._front_parse_mono = 0.0
        self._rear_parse_mono = 0.0
        self._front_voxel_mono = 0.0
        self._rear_voxel_mono = 0.0
        self._depth_ema_disp: list[float] = []
        self._depth_ema_hits: list[int] = []
        self._depth_ema_miss: list[int] = []
        self._depth_ema_frames = 0
        self._depth_stable_grid: dict[str, Any] | None = None
        self._stationary_state = True
        self._stationary_anchor_pose: tuple[float, float, float] | None = None
        self._cal_colored_lidar: tuple[float, dict[str, Any], dict[str, Any] | None] | None = None
        self._cal_fusion_mono = 0.0
        self._use_cpp_viz = os.environ.get("EDGE_USE_CPP_VIZ", "0") == "1"
        self._prefer_cpp_data_plane = prefer_cpp_data_plane()
        self._cpp_viz_topic = os.environ.get("EDGE_CPP_VIZ_TOPIC", "/edge/perception/viz_preview")
        self._cpp_reader = CppVizShmReader()
        self._perimeter_cache = PerimeterSectorCache()
        self._last_battery_probe_mono = float("-inf")
        self._subs: dict[str, Any] = {}

        if node is not None:
            self._attach_ros(node)

    @property
    def _cpp_viz(self) -> tuple[float, dict[str, Any]] | None:
        return self._cpp_reader.payload_entry

    @_cpp_viz.setter
    def _cpp_viz(self, value: tuple[float, dict[str, Any]] | None) -> None:
        self._cpp_reader.payload_entry = value

    @property
    def _cpp_viz_shm_ref(self) -> tuple[float, str, int] | None:
        return self._cpp_reader.shm_ref

    @_cpp_viz_shm_ref.setter
    def _cpp_viz_shm_ref(self, value: tuple[float, str, int] | None) -> None:
        self._cpp_reader.shm_ref = value

    @property
    def _cpp_viz_shm_seq(self) -> int:
        return self._cpp_reader.shm_seq

    @_cpp_viz_shm_seq.setter
    def _cpp_viz_shm_seq(self, value: int) -> None:
        self._cpp_reader.shm_seq = int(value)

    def reset_time(self) -> None:
        """Clear observations registered in the previous ROS clock epoch."""
        with self._lock:
            self._cloud_epoch += 1
            self._registered_clouds.clear()
            self._color_images.clear()
            self._matched_lidar = None
            self._cal_colored_lidar = None
            self._front_rosette_ring.clear()
            self._rear_rosette_ring.clear()
            self._front_static_voxels.clear()
            self._rear_static_voxels.clear()
            self._front_static_frames = 0
            self._rear_static_frames = 0
            self._depth_ema_disp.clear()
            self._depth_ema_hits.clear()
            self._depth_ema_miss.clear()
            self._depth_ema_frames = 0
            self._depth_stable_grid = None
            self._stationary_anchor_pose = None
            self._semantics.reset_time()

    def _semantic_now(self):
        if getattr(self._node, "environment", None) == "simulation":
            return getattr(self._node, "sim_clock", None)
        return time.time()

    def _on_semantic(self, message):
        self._semantics.receive(message, self._semantic_now())

    def _attach_ros(self, node: Any) -> None:
        from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
        from std_msgs.msg import String

        semantic_sub = node.create_subscription(String, self._semantics.topic, self._on_semantic, qos_profile_sensor_data)
        self._semantics.topic = semantic_sub.topic_name

        node.create_subscription(String, "/edge/localization/status", self._on_loc_status, 10)
        node.create_subscription(String, "/edge/perception/lidar_quality", self._on_lidar_quality, 10)
        node.create_subscription(String, os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga"), self._on_rtk, 10)
        if (self._use_cpp_viz or self._prefer_cpp_data_plane) and self._cpp_viz_topic:
            viz_qos = QoSProfile(depth=2, reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST)
            self._subs["cpp_viz"] = node.create_subscription(String, self._cpp_viz_topic, self._on_cpp_viz, viz_qos)
        node.create_timer(1.0, self._discover_dynamic_topics)

    def _apply_cpp_topics_locked(self, discovered: dict[str, str]) -> None:
        if "front_topic" in discovered:
            self._front_lidar_topic = discovered["front_topic"]
        if "rear_topic" in discovered:
            self._rear_lidar_topic = discovered["rear_topic"]
        if "rgb_topic" in discovered:
            self._rgb_topic = discovered["rgb_topic"]
        if "depth_topic" in discovered:
            self._depth_topic = discovered["depth_topic"]

    def _on_cpp_viz(self, msg: Any) -> None:
        try:
            payload = json.loads(msg.data)
        except (ValueError, TypeError):
            return
        if isinstance(payload, dict) and payload.get("schema_version") == 1:
            now = time.monotonic()
            with self._lock:
                discovered = self._cpp_reader.ingest_payload(payload, now)
                self._apply_cpp_topics_locked(discovered)
            if hasattr(self._node, "bump_state_version"):
                self._node.bump_state_version()

    def _cpp_data_plane_active_locked(self, now: float) -> bool:
        return self._use_cpp_viz or (self._prefer_cpp_data_plane and self._cpp_reader.is_fresh(now))

    def latest_cpp_local_grid(self, now: float | None = None) -> tuple[float, dict[str, Any]] | None:
        """Return `(recv_mono, local_grid_dict)` from C++20 /dev/shm snapshot (SDD-080)."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if not self._cpp_data_plane_active_locked(ts):
                return None
            return self._cpp_reader.latest_local_grid(ts)

    def _resolve_cpp_viz_locked(self, now: float) -> dict[str, Any] | None:
        payload, discovered = self._cpp_reader.resolve(now)
        if discovered:
            self._apply_cpp_topics_locked(discovered)
        return payload

    def _discover_dynamic_topics(self) -> None:
        from rclpy.qos import qos_profile_sensor_data
        from sensor_msgs.msg import BatteryState, CameraInfo, Image, PointCloud2

        now = time.monotonic()
        with self._lock:
            cpp_active = self._cpp_data_plane_active_locked(now)
            has_battery = "battery" in self._subs
        if cpp_active:
            # SDD-078 / SDD-094: Python console MUST NOT subscribe to high-frequency raw RGB/Depth/PointCloud2 streams.
            if has_battery or (now - self._last_battery_probe_mono) < 10.0:
                return
            self._last_battery_probe_mono = now
            topics = dict(self._node.get_topic_names_and_types())
            for cand in ("/lingao/battery_state", "/battery_state"):
                if "sensor_msgs/msg/BatteryState" in topics.get(cand, []):
                    self._subs["battery"] = self._node.create_subscription(BatteryState, cand, self._on_battery, 10)
                    break
            return

        topics = dict(self._node.get_topic_names_and_types())

        if "rgb" not in self._subs:
            for cand in (
                os.environ.get("EDGE_RGB_TOPIC", ""),
                "/camera/camera/color/image_raw",
                "/model/edge_rover/rgbd/image_raw",
                "/camera/color/image_raw",
            ):
                if cand and "sensor_msgs/msg/Image" in topics.get(cand, []):
                    self._rgb_topic = cand
                    self._subs["rgb"] = self._node.create_subscription(Image, cand, self._on_rgb, qos_profile_sensor_data)
                    break

        if "camera_info" not in self._subs:
            for cand in (
                os.environ.get("EDGE_CAMERA_INFO_TOPIC", ""),
                "/camera/camera/color/camera_info",
                "/model/edge_rover/rgbd/camera_info",
                "/camera/color/camera_info",
            ):
                if cand and "sensor_msgs/msg/CameraInfo" in topics.get(cand, []):
                    self._camera_info_topic = cand
                    self._subs["camera_info"] = self._node.create_subscription(
                        CameraInfo, cand, self._on_camera_info, qos_profile_sensor_data
                    )
                    break

        if "depth" not in self._subs:
            for cand in (
                os.environ.get("EDGE_DEPTH_TOPIC", ""),
                "/camera/camera/aligned_depth_to_color/image_raw",
                "/camera/camera/depth/image_rect_raw",
                "/model/edge_rover/rgbd/depth/image_raw",
                "/camera/depth/image_rect_raw",
            ):
                if cand and "sensor_msgs/msg/Image" in topics.get(cand, []):
                    self._depth_topic = cand
                    self._subs["depth"] = self._node.create_subscription(Image, cand, self._on_depth, qos_profile_sensor_data)
                    break

        configured = os.getenv("EDGE_RGBD_CLOUD_TOPIC")
        rgbd_topics = (configured,) if configured else ("/camera/camera/depth/color/points", "/edge/rgbd/points")
        for kind, candidates in (("rgbd_cloud", rgbd_topics),
                                 ("colored_lidar_cloud", (self._cloud_topics["colored_lidar_cloud"],))):
            if kind in self._subs:
                continue
            for topic in candidates:
                if not topic or "sensor_msgs/msg/PointCloud2" not in topics.get(topic, ()):
                    continue
                if self._rgbd_tf is None:
                    try:
                        from tf2_ros import Buffer, TransformListener
                        self._rgbd_tf = Buffer(node=self._node)
                        self._rgbd_listener = TransformListener(self._rgbd_tf, self._node)
                    except ImportError:
                        pass  # Clouds already in the body frame need no TF client.
                from rclpy.qos import QoSProfile, ReliabilityPolicy
                self._subs[kind] = self._node.create_subscription(
                    PointCloud2, topic, lambda msg, k=kind: self._on_registered_cloud(msg, k),
                    QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT))
                self._cloud_topics[kind] = self._subs[kind].topic_name
                break

        prefer_filtered = os.environ.get("EDGE_PREFER_RAW_LIDAR", "0") != "1"
        for key, raw_topic, filtered_topic, pitch, yaw in (
            ("front_lidar", self._front_lidar_topic, os.environ.get("EDGE_FRONT_FILTERED_TOPIC", "/livox/lidar_front/filtered"), 0.6977, 0.0),
            ("rear_lidar", self._rear_lidar_topic, os.environ.get("EDGE_REAR_FILTERED_TOPIC", "/livox/lidar_rear/filtered"), 0.0, math.pi),
        ):
            filtered_ready = prefer_filtered and bool(filtered_topic) and "sensor_msgs/msg/PointCloud2" in topics.get(filtered_topic, [])
            active_topic = filtered_topic if filtered_ready else raw_topic
            if key in self._subs:
                cur_topic = self._front_lidar_topic if key == "front_lidar" else self._rear_lidar_topic
                if not (filtered_ready and cur_topic != filtered_topic):
                    continue
                try:
                    self._node.destroy_subscription(self._subs.pop(key))
                except Exception:
                    self._subs.pop(key, None)
            if not active_topic:
                continue
            t_list = topics.get(active_topic, [])
            cloud_type = PointCloud2 if "sensor_msgs/msg/PointCloud2" in t_list else None
            if cloud_type is None and "livox_ros_driver2/msg/CustomMsg" in t_list:
                try:
                    from rosidl_runtime_py.utilities import get_message
                    cloud_type = get_message("livox_ros_driver2/msg/CustomMsg")
                except (ValueError, ImportError, AttributeError):
                    continue
            if cloud_type is not None:
                if key == "front_lidar":
                    self._front_lidar_topic = active_topic
                else:
                    self._rear_lidar_topic = active_topic
                from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
                sub_qos = qos_profile_sensor_data
                try:
                    pubs = self._node.get_publishers_info_by_topic(active_topic)
                    if any(getattr(getattr(p, "qos_profile", None), "reliability", None) == ReliabilityPolicy.RELIABLE for p in pubs):
                        sub_qos = QoSProfile(depth=2, reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST)
                except Exception:
                    pass
                self._subs[key] = self._node.create_subscription(
                    cloud_type, active_topic, lambda msg, k=key, p=pitch, y=yaw: self._on_cloud(k, msg, p, y),
                    sub_qos,
                )

        if "battery" not in self._subs:
            for cand in ("/lingao/battery_state", "/battery_state"):
                if "sensor_msgs/msg/BatteryState" in topics.get(cand, []):
                    self._subs["battery"] = self._node.create_subscription(BatteryState, cand, self._on_battery, 10)
                    break

    def _rgbd_stamp_fresh(self, stamp_ns: int) -> bool:
        if getattr(self._node, "environment", None) == "simulation":
            now = self._node.sim_clock
            if now is None:
                return False
        else:
            now = time.time()
        return stamp_ns > 0 and -0.10 <= now - stamp_ns * 1e-9 <= RGBD_CLOUD_TTL_S

    def _rgbd_matrix(self, source_frame: str, stamp: Any) -> tuple | None:
        if source_frame == self._body_frame:
            return rotation((0, 0, 0), (0, 0, 0, 1))
        if self._rgbd_tf is None:
            return None
        from rclpy.time import Time
        from tf2_ros import TransformException
        try:
            tf = self._rgbd_tf.lookup_transform(self._body_frame, source_frame, Time.from_msg(stamp)).transform
            t, q = tf.translation, tf.rotation
            return rotation((t.x, t.y, t.z), (q.x, q.y, q.z, q.w))
        except (TransformException, ValueError):
            return None

    def _on_registered_cloud(self, msg: Any, kind: str) -> None:
        now = time.monotonic()
        stamp = msg.header.stamp
        stamp_ns = stamp.sec * 1_000_000_000 + stamp.nanosec
        frame = msg.header.frame_id
        with self._lock:
            epoch = self._cloud_epoch
            received, previous = self._registered_clouds.get(kind, (0.0, None))
            if previous and self._rgbd_stamp_fresh(int(previous["stamp_ns"])):
                if stamp_ns <= int(previous["stamp_ns"]) or now - received < 0.2:
                    return
        lidar_color = kind == "colored_lidar_cloud"
        result = None
        if frame and 0 <= stamp.nanosec < 1_000_000_000 and self._rgbd_stamp_fresh(stamp_ns):
            matrix = self._rgbd_matrix(frame, stamp)
            if matrix is not None:
                result = registered_cloud_preview(msg, matrix, lidar_color=lidar_color)
        if result is not None:
            result.update(source_id="lidar_camera_rgb" if lidar_color else "rgbd_registered",
                          topic=self._cloud_topics[kind], source_frame=frame,
                          frame=self._body_frame, stamp_ns=str(stamp_ns),
                          registration="same_frame" if frame == self._body_frame else "tf_at_sample")
            if lidar_color and self._color_image_topic:
                result["image_topic"] = self._color_image_topic
        with self._lock:
            if epoch == self._cloud_epoch and now >= self._registered_clouds.get(kind, (0.0, None))[0]:
                self._registered_clouds[kind] = (now, result)
                if lidar_color:
                    self._match_lidar_image()

    def _match_lidar_image(self):
        received, cloud = self._registered_clouds.get("colored_lidar_cloud", (0, None))
        if cloud and self._color_image_topic:
            for stamp, preview in reversed(self._color_images):
                if stamp == cloud["stamp_ns"]:
                    self._matched_lidar = (received, cloud, dict(preview, stamp_ns=stamp, topic=self._color_image_topic))
                    break

    def _fresh_cloud(self, kind, now):
        received, cloud = self._registered_clouds.get(kind, (0.0, None))
        if cloud and now - received <= RGBD_CLOUD_TTL_S and self._rgbd_stamp_fresh(int(cloud["stamp_ns"])):
            return cloud
        return None

    def refresh_active_calibration(self, *, force: bool = False) -> dict[str, Any] | None:
        """Hot-reload active_calibration.json whenever a calibration or recalibration publishes a new revision."""
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._active_cal_check_mono) < 0.50:
                return self._active_cal
            self._active_cal_check_mono = now
            path = self._active_cal_path
        if not path:
            with self._lock:
                self._active_cal = None
                self._active_cal_stat = None
                self._cal_colored_lidar = None
            return None
        try:
            st = os.stat(path)
            sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            with self._lock:
                self._active_cal = None
                self._active_cal_stat = None
                self._cal_colored_lidar = None
            return None
        with self._lock:
            if not force and sig == self._active_cal_stat:
                return self._active_cal
        loaded = load_active_calibration(path)
        with self._lock:
            changed = (loaded or {}).get("calibration_revision") != (self._active_cal or {}).get("calibration_revision")
            self._active_cal = loaded
            self._active_cal_stat = sig
            if changed or loaded is None:
                self._cal_colored_lidar = None
        if loaded is not None:
            self._recompute_calibrated_lidar_color(force=True)
        return loaded

    def _on_camera_info(self, msg: Any) -> None:
        raw_k = getattr(msg, "k", None)
        k = [float(v) for v in raw_k] if raw_k is not None else []
        if len(k) != 9:
            return
        raw_d = getattr(msg, "d", None)
        d = [float(v) for v in raw_d] if raw_d is not None else []
        norm = normalize_camera_intrinsics(
            k,
            width=int(getattr(msg, "width", 0) or 0) or None,
            height=int(getattr(msg, "height", 0) or 0) or None,
            distortion_model=str(getattr(msg, "distortion_model", "plumb_bob") or "plumb_bob"),
            d=d,
            frame=str(getattr(getattr(msg, "header", None), "frame_id", "") or "camera_color_optical_frame"),
            source="camera_info",
        )
        if norm is not None:
            with self._lock:
                self._camera_info = norm

    def _recompute_calibrated_lidar_color(self, *, force: bool = False) -> None:
        """Fuse live front Mid-360 points + D435 RGB using the hot-loaded verified calibration parameters."""
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._cal_fusion_mono) < 0.50:
                return
            active = self._active_cal
            if not active or not isinstance(active.get("extrinsics"), dict) or "front" not in active["extrinsics"]:
                self._cal_colored_lidar = None
                return
            if self._fresh_cloud("colored_lidar_cloud", now) is not None:
                return
            rgb_raw = self._rgb_raw
            front_raw = self._front_lidar_sensor
            depth_raw = self._depth_raw
            cam_info = self._camera_info
            rgb_topic = self._rgb_topic
            front_topic = self._front_lidar_topic
            body_frame = self._body_frame
            if not rgb_raw or not front_raw:
                return
            if (now - rgb_raw["mono"]) > 1.8 or (now - front_raw["mono"]) > 1.8:
                return
            if abs(rgb_raw["mono"] - front_raw["mono"]) > 0.65:
                return
            intrinsics = active.get("camera_intrinsics") or cam_info
            if not intrinsics:
                return
            front_ext = active["extrinsics"]["front"]
            self._cal_fusion_mono = now

        use_depth = depth_raw is not None and (now - depth_raw["mono"]) <= 1.8
        projected = project_calibrated_lidar_to_rgb(
            front_raw["points"],
            rgb_data=rgb_raw["data"],
            img_width=rgb_raw["width"],
            img_height=rgb_raw["height"],
            img_step=rgb_raw["step"],
            img_encoding=rgb_raw["encoding"],
            intrinsics=intrinsics,
            extrinsic_cam_from_lidar=front_ext,
            depth_data=depth_raw["data"] if use_depth else None,
            depth_width=depth_raw["width"] if use_depth else 0,
            depth_height=depth_raw["height"] if use_depth else 0,
            depth_step=depth_raw["step"] if use_depth else 0,
            depth_encoding=depth_raw["encoding"] if use_depth else "",
            lidar_id=0,
            max_points=2400,
        )
        if projected is None:
            return
        stamp_str = str(rgb_raw["stamp_ns"])
        projected.update(
            source_id="lidar_camera_rgb",
            topic=front_topic or "/livox/lidar_192_168_123_210",
            image_topic=rgb_topic or "/camera/camera/color/image_raw",
            source_frame=front_ext.get("child_frame", "front_mid360"),
            frame=body_frame,
            stamp_ns=stamp_str,
            registration="calibrated_extrinsic",
            calibration_revision=active["calibration_revision"],
            calibration_history_count=active.get("calibration_history_count", 1),
        )
        matched_img = None
        if isinstance(rgb_raw.get("preview"), dict):
            matched_img = dict(
                rgb_raw["preview"],
                stamp_ns=stamp_str,
                topic=rgb_topic or "/camera/camera/color/image_raw",
            )
        with self._lock:
            self._cal_colored_lidar = (now, projected, matched_img)

    def _on_rgb(self, msg: Any) -> None:
        now = time.monotonic()
        with self._lock:
            pairing = self._color_image_topic and self._rgb_topic == self._color_image_topic
            epoch = self._cloud_epoch
            if now - self._rgb_mono < (0.14 if pairing else 0.30):
                return
        preview = downsample_rgb_image(
            msg.data,
            width=int(msg.width),
            height=int(msg.height),
            step=int(msg.step),
            encoding=str(msg.encoding),
        )
        if preview is not None:
            stamp = getattr(getattr(msg, "header", None), "stamp", None)
            stamp_ns = (
                int(stamp.sec) * 1_000_000_000 + int(stamp.nanosec)
                if stamp is not None and (int(stamp.sec) > 0 or int(stamp.nanosec) > 0)
                else time.time_ns()
            )
            with self._lock:
                self._rgb = preview
                self._rgb_mono = now
                self._rgb_raw = {
                    "data": bytes(msg.data),
                    "width": int(msg.width),
                    "height": int(msg.height),
                    "step": int(msg.step),
                    "encoding": str(msg.encoding),
                    "stamp_ns": stamp_ns,
                    "mono": now,
                    "preview": preview,
                }
                if pairing and epoch == self._cloud_epoch:
                    if self._rgbd_stamp_fresh(stamp_ns):
                        self._color_images.append((str(stamp_ns), preview))
                        self._match_lidar_image()
            self._recompute_calibrated_lidar_color()

    def _stabilize_depth_grid(self, preview: dict[str, Any]) -> dict[str, Any]:
        """Disparity-domain (1/Z) temporal EMA + dropout hold for stationary D435 depth grids.

        Instantly overwrites on real depth jumps (> max(90mm, 7%)) and clears on robot motion
        so dynamic obstacles never leave ghost trails while static surfaces stop jumping.
        """
        cells = preview.get("cells_mm") or []
        n = len(cells)
        if not n or not self._stationary_state:
            self._depth_ema_disp.clear()
            self._depth_ema_hits.clear()
            self._depth_ema_miss.clear()
            self._depth_ema_frames = 0
            return preview
        if len(self._depth_ema_disp) != n:
            self._depth_ema_disp = [0.0] * n
            self._depth_ema_hits = [0] * n
            self._depth_ema_miss = [0] * n
            self._depth_ema_frames = 0
        self._depth_ema_frames += 1
        warmed = self._depth_ema_frames >= 4
        disp_buf = self._depth_ema_disp
        hits_buf = self._depth_ema_hits
        miss_buf = self._depth_ema_miss
        out_cells = [0] * n
        for i, mm in enumerate(cells):
            if mm > 0:
                d_new = 1000.0 / float(mm)
                prev_d = disp_buf[i]
                if prev_d > 0.0 and hits_buf[i] > 0:
                    prev_mm = 1000.0 / prev_d
                    if abs(mm - prev_mm) > max(90.0, 0.07 * prev_mm):
                        disp_buf[i] = d_new
                        hits_buf[i] = 1
                    else:
                        disp_buf[i] = prev_d + 0.25 * (d_new - prev_d)
                        if hits_buf[i] < 32:
                            hits_buf[i] += 1
                else:
                    disp_buf[i] = d_new
                    hits_buf[i] = 1
                miss_buf[i] = 0
                if not warmed or hits_buf[i] >= 2:
                    out_cells[i] = int(round(1000.0 / disp_buf[i]))
            else:
                if hits_buf[i] >= 3 and disp_buf[i] > 0.0 and miss_buf[i] < 2:
                    miss_buf[i] += 1
                    out_cells[i] = int(round(1000.0 / disp_buf[i]))
                else:
                    disp_buf[i] = 0.0
                    hits_buf[i] = 0
                    miss_buf[i] = 0
        return {**preview, "cells_mm": out_cells}

    def _on_depth(self, msg: Any) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._depth_mono < 0.18:
                return
        preview = downsample_depth_image(
            msg.data,
            width=int(msg.width),
            height=int(msg.height),
            step=int(msg.step),
            encoding=str(msg.encoding),
        )
        if preview is not None:
            with self._lock:
                self._depth = preview
                self._depth_stable_grid = self._stabilize_depth_grid(preview)
                self._depth_mono = now
                self._depth_raw = {
                    "data": bytes(msg.data),
                    "width": int(msg.width),
                    "height": int(msg.height),
                    "step": int(msg.step),
                    "encoding": str(msg.encoding),
                    "mono": now,
                }

    @staticmethod
    def _merge_stationary_voxels(
        voxels: dict[tuple[int, int, int], list[float]],
        pts: list[list[float]],
        now: float,
        *,
        voxel_m: float = 0.04,
        ttl_s: float = 8.0,
        max_voxels: int = 16000,
        z_min: float = -0.12,
        z_max: float = 2.10,
    ) -> None:
        """Accumulate Mid-360 rosette hits into EMA-smoothed persistent 4 cm voxels (zero frame flicker)."""
        inv = 1.0 / voxel_m
        for pt in pts:
            bx, by, bz = float(pt[0]), float(pt[1]), float(pt[2])
            if not (z_min <= bz <= z_max) or (bx * bx + by * by) > 81.0:
                continue
            key = (int(math.floor(bx * inv)), int(math.floor(by * inv)), int(math.floor(bz * inv)))
            entry = voxels.get(key)
            if entry is not None:
                hits = entry[3] + 1.0
                alpha = 1.0 / min(12.0, hits)
                entry[0] += alpha * (bx - entry[0])
                entry[1] += alpha * (by - entry[1])
                entry[2] += alpha * (bz - entry[2])
                entry[3] = hits
                entry[4] = now
            elif len(voxels) < max_voxels:
                voxels[key] = [bx, by, bz, 1.0, now]
        if voxels:
            cutoff = now - ttl_s
            stale = [k for k, v in voxels.items() if v[4] < cutoff]
            for k in stale:
                del voxels[k]

    @staticmethod
    def _select_stable_voxels(
        voxels: dict[tuple[int, int, int], list[float]],
        frames: int,
        limit: int,
    ) -> list[list[float]]:
        """Deterministic workspace-first selection suppressing single-hit specks at all distances."""
        if not voxels or limit <= 0:
            return []
        min_hits = 2.0 if frames >= 5 else 1.0
        tier_corridor: list[tuple[int, float, float, float]] = []
        tier0: list[tuple[int, float, float, float]] = []
        tier1: list[tuple[int, float, float, float]] = []
        tier2: list[tuple[int, float, float, float]] = []
        for (kx, ky, kz), entry in voxels.items():
            bx, by, bz, hits = entry[0], entry[1], entry[2], entry[3]
            if hits < min_hits:
                continue
            r2 = bx * bx + by * by
            # Deterministic voxel hash keeps the exact same spatial sample stable frame-to-frame
            h = ((kx * 73856093) ^ (ky * 19349663) ^ (kz * 83492791)) & 0xFFFF
            if _in_forward_target_corridor(bx, by, bz):
                tier_corridor.append((h, bx, by, bz))
            elif r2 <= 23.04 and bz <= 1.85:  # <= 4.8 m workspace core
                tier0.append((h, bx, by, bz))
            elif bz <= 1.95:
                tier1.append((h, bx, by, bz))
            else:
                tier2.append((h, bx, by, bz))
        tier_corridor.sort(key=lambda item: item[0])
        if len(tier_corridor) >= limit:
            chosen = tier_corridor[:limit]
        else:
            tier0.sort(key=lambda item: item[0])
            chosen = tier_corridor + tier0[: limit - len(tier_corridor)]
            if len(chosen) < limit:
                tier1.sort(key=lambda item: item[0])
                chosen.extend(tier1[: limit - len(chosen)])
                if len(chosen) < limit:
                    tier2.sort(key=lambda item: item[0])
                    chosen.extend(tier2[: limit - len(chosen)])
        return [[round(x, 3), round(y, 3), round(z, 3)] for _, x, y, z in chosen]

    def _on_cloud(self, key: str, msg: Any, pitch: float, yaw: float) -> None:
        now = time.monotonic()
        with self._lock:
            if key == "front_lidar":
                if self._front_lidar is not None:
                    self._front_lidar_mono = now
                if now - self._front_parse_mono < 0.35:
                    return
                self._front_parse_mono = now
            else:
                if self._rear_lidar is not None:
                    self._rear_lidar_mono = now
                if now - self._rear_parse_mono < 0.35:
                    return
                self._rear_parse_mono = now
        mount = (0.215, 0.0, 0.200) if key == "front_lidar" else (-0.170, 0.110, 0.250)
        polar = summarize_pointcloud_polar(msg, pitch_rad=pitch, yaw_rad=yaw, mount_xyz=mount, max_3d_points=4200)
        with self._lock:
            pts_hi = list(polar.get("_pts_hi") or [])
            if key == "front_lidar":
                self._front_lidar = polar
                self._front_lidar_mono = now
                self._front_rosette_ring.append((now, pts_hi))
                sensor_pts = list(polar.get("_pts_sensor") or [])
                if self._stationary_state:
                    if self._front_static_frames < 10 or (now - self._front_voxel_mono) >= 1.0:
                        self._merge_stationary_voxels(self._front_static_voxels, pts_hi, now)
                        self._front_static_frames += 1
                        self._front_stable_cache = self._select_stable_voxels(
                            self._front_static_voxels, self._front_static_frames, 4200
                        )
                        self._merge_stationary_voxels(
                            self._front_sensor_voxels, sensor_pts, now,
                            voxel_m=0.04, ttl_s=8.0, max_voxels=12000, z_min=-3.5, z_max=3.5,
                        )
                        self._front_sensor_frames += 1
                        self._front_voxel_mono = now
                        stable_sensor = self._select_stable_voxels(
                            self._front_sensor_voxels, self._front_sensor_frames, 4800
                        )
                        if stable_sensor:
                            self._front_lidar_sensor = {"points": stable_sensor, "mono": now}
                    elif self._front_lidar_sensor is not None:
                        self._front_lidar_sensor["mono"] = now
                if not self._stationary_state or self._front_lidar_sensor is None:
                    self._front_lidar_sensor = {"points": sensor_pts, "mono": now}
            else:
                self._rear_lidar = polar
                self._rear_lidar_mono = now
                self._rear_rosette_ring.append((now, pts_hi))
                if self._stationary_state:
                    if self._rear_static_frames < 10 or (now - self._rear_voxel_mono) >= 1.0:
                        self._merge_stationary_voxels(self._rear_static_voxels, pts_hi, now)
                        self._rear_static_frames += 1
                        self._rear_stable_cache = self._select_stable_voxels(
                            self._rear_static_voxels, self._rear_static_frames, 2200
                        )
                        self._rear_voxel_mono = now
        if key == "front_lidar":
            self._recompute_calibrated_lidar_color()

    def _on_loc_status(self, msg: Any) -> None:
        try:
            payload = json.loads(msg.data)
        except ValueError:
            return
        if isinstance(payload, dict):
            with self._lock:
                self._loc_status = payload
                self._loc_mono = time.monotonic()

    def _on_lidar_quality(self, msg: Any) -> None:
        try:
            payload = json.loads(msg.data)
        except ValueError:
            return
        if isinstance(payload, dict):
            with self._lock:
                self._lidar_quality = payload
                self._lidar_quality_mono = time.monotonic()

    def _on_rtk(self, msg: Any) -> None:
        try:
            obs = parse_rtk_gngga_json(msg.data)
        except ValueError:
            return
        with self._lock:
            self._rtk = {
                "fix_quality": obs.fix_quality,
                "quality_label": obs.quality_label,
                "satellites": obs.satellites,
                "hdop": obs.hdop,
                "latitude": round(obs.latitude, 7),
                "longitude": round(obs.longitude, 7),
                "altitude": round(obs.altitude, 3),
                "admitted_tight": obs.admitted_tight,
            }
            self._rtk_mono = time.monotonic()

    def _on_battery(self, msg: Any) -> None:
        with self._lock:
            pct = float(msg.percentage) if math.isfinite(msg.percentage) else None
            if pct is not None and pct <= 1.0:
                pct = round(pct * 100.0, 1)
            self._battery = {
                "voltage_v": round(float(msg.voltage), 2) if math.isfinite(msg.voltage) else None,
                "percentage": pct,
                "current_a": round(float(msg.current), 2) if math.isfinite(msg.current) else None,
            }
            self._battery_mono = time.monotonic()

    def summary(self, snap: dict[str, Any]) -> dict[str, Any]:
        """Compact summary embedded into /api/state for instant robot digital-twin rendering."""
        now = time.monotonic()
        src = snap.get("sources") or {}
        perimeter = self._perimeter_cache.compute(src.get("scan") or {})

        active_cal = self.refresh_active_calibration()
        with self._lock:
            loc = (self._loc_status or {}) if now - self._loc_mono <= 3.0 else {}
            if self._cpp_data_plane_active_locked(now):
                cpp_payload = self._resolve_cpp_viz_locked(now)
                rgb_fresh = bool(cpp_payload and cpp_payload.get("rgb_fresh"))
                depth_fresh = bool(cpp_payload and cpp_payload.get("depth_fresh"))
                f_fresh = bool(cpp_payload and cpp_payload.get("front_fresh"))
                r_fresh = bool(cpp_payload and cpp_payload.get("rear_fresh"))
                rgbd_cloud = None
                cloud_fresh = False
                rgb_preview = cpp_payload.get("rgb_preview") if (cpp_payload and rgb_fresh) else None
                colored_lidar = cpp_payload.get("colored_lidar_cloud") if (cpp_payload and rgb_fresh and f_fresh) else None
                matched_image = rgb_preview if (colored_lidar and rgb_preview) else None
                rtk_fresh = self._rtk is not None and (now - self._rtk_mono) <= 5.0
                bat_fresh = self._battery is not None and (now - self._battery_mono) <= 10.0
                cal_lifecycle = evaluate_calibration_lifecycle(
                    active_cal,
                    recalibration_interval_days=self._recal_interval_days,
                    has_live_colored_cloud=bool(colored_lidar),
                    has_live_rgb=rgb_fresh,
                    has_live_front_lidar=f_fresh,
                )
                cal_state = cal_lifecycle["state"] if active_cal is not None else str(loc.get("calibration_state") or "uncalibrated_nominal")
                perc_src = (src.get("perception") or {})
                perc_data = (perc_src.get("data") or {}) if perc_src.get("fresh") else {}
                lq = (self._lidar_quality or {}) if now - self._lidar_quality_mono <= 3.0 else {}
                active_sources = list(loc.get("active_scan_sources") or perc_data.get("active_scan_sources") or [])
                if not active_sources and (src.get("scan") or {}).get("fresh"):
                    active_sources.append("fused_scan")
                front_lq = (lq.get("streams") or {}).get("front") if isinstance(lq.get("streams"), dict) else None
                slam_map = {
                    "backend": str(loc.get("slam_backend") or "wheel_imu_local"),
                    "engine": str(perc_data.get("engine") or lq.get("engine") or loc.get("perception_engine") or "cpp_O3"),
                    "mode": str(loc.get("mode") or "UNALIGNED"),
                    "aligned": bool(loc.get("aligned")),
                    "fast_livo2_active": bool(loc.get("fast_livo2_active")),
                    "fast_livo2_cloud_fresh": bool(loc.get("fast_livo2_cloud_fresh")),
                    "fast_livo2_ready": bool(lq.get("fast_livo2_ready")),
                    "lidar_proc_ms": front_lq.get("proc_ms") if isinstance(front_lq, dict) else None,
                    "viz_proc_ms": cpp_payload.get("proc_ms") if cpp_payload else None,
                    "map_proc_us": perc_data.get("map_proc_us"),
                    "scan_proc_us": perc_data.get("scan_proc_us"),
                    "map_hz": (src.get("map") or {}).get("rate_hz"),
                    "scan_hz": (src.get("scan") or {}).get("rate_hz"),
                }
                return {
                    "embodiment": "lingao_orin_nx_wheeled",
                    "body_frame": (cpp_payload.get("body_frame") if cpp_payload else None) or self._body_frame,
                    "rgbd_cloud": rgbd_cloud,
                    "colored_lidar_cloud": colored_lidar,
                    "lidar_color_image": matched_image,
                    "rgb_preview": rgb_preview,
                    "calibration_state": cal_state,
                    "calibration": cal_lifecycle,
                    "slam_map": slam_map,
                    "active_scan_sources": active_sources,
                    "semantic_observations": self._semantics.registered(src, now, self._semantic_now()),
                    "perimeter_m": perimeter,
                    "d435_sectors_m": cpp_payload.get("d435_sectors_m") if (cpp_payload and depth_fresh) else None,
                    "cloud_3d": (cpp_payload.get("cloud_3d") or []) if cpp_payload else [],
                    "cloud_3d_b64": (cpp_payload.get("cloud_3d_b64") or "") if cpp_payload else "",
                    "local_avoidance": cpp_payload.get("local_avoidance") if cpp_payload else None,
                    "rtk": self._rtk if rtk_fresh else loc.get("rtk"),
                    "battery": self._battery if bat_fresh else None,
                    "hotspots": {
                        "d435": {"fresh": rgb_fresh or depth_fresh, "rgb_fresh": rgb_fresh,
                                 "depth_fresh": depth_fresh, "cloud_fresh": False,
                                 "rgb_topic": self._rgb_topic, "depth_topic": self._depth_topic,
                                 "cloud_topic": ""},
                        "front_mid360": {"fresh": f_fresh, "topic": self._front_lidar_topic},
                        "rear_mid360": {"fresh": r_fresh, "topic": self._rear_lidar_topic},
                        "rtk": {"fresh": rtk_fresh, "topic": os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga")},
                        "imu": {"fresh": bool((src.get("imu") or {}).get("fresh")), "topic": (src.get("imu") or {}).get("topic", "/imu")},
                        "chassis": {"fresh": bool((src.get("odom") or {}).get("fresh")), "topic": (src.get("odom") or {}).get("topic", "/odom")},
                    },
                }

            rgb_fresh = self._rgb is not None and (now - self._rgb_mono) <= 3.0
            depth_fresh = self._depth is not None and (now - self._depth_mono) <= 3.0
            rgbd_cloud = self._fresh_cloud("rgbd_cloud", now)
            colored_lidar = self._fresh_cloud("colored_lidar_cloud", now)
            matched_image = None
            if colored_lidar and self._matched_lidar:
                received, paired, preview = self._matched_lidar
                # ROS callbacks may arrive in either order. Display a complete pair for at
                # most one second while waiting for the next frame's corresponding image.
                if now - received <= 1.0 and self._rgbd_stamp_fresh(int(paired["stamp_ns"])):
                    colored_lidar, matched_image = paired, preview
            elif colored_lidar is None and active_cal is not None and self._cal_colored_lidar is not None:
                c_mono, c_cloud, c_img = self._cal_colored_lidar
                if (now - c_mono) <= RGBD_CLOUD_TTL_S:
                    colored_lidar, matched_image = c_cloud, c_img
            cloud_fresh = rgbd_cloud is not None
            f_fresh = self._front_lidar is not None and now - self._front_lidar_mono <= 4.0
            r_fresh = self._rear_lidar is not None and now - self._rear_lidar_mono <= 4.0
            rtk_fresh = self._rtk is not None and (now - self._rtk_mono) <= 5.0
            bat_fresh = self._battery is not None and (now - self._battery_mono) <= 10.0

            cal_lifecycle = evaluate_calibration_lifecycle(
                active_cal,
                recalibration_interval_days=self._recal_interval_days,
                has_live_colored_cloud=bool(colored_lidar),
                has_live_rgb=rgb_fresh,
                has_live_front_lidar=f_fresh,
            )
            if active_cal is not None:
                cal_state = cal_lifecycle["state"]
            else:
                cal_state = str(loc.get("calibration_state") or "uncalibrated_nominal")
            perc_src = (src.get("perception") or {})
            perc_data = (perc_src.get("data") or {}) if perc_src.get("fresh") else {}
            lq = (self._lidar_quality or {}) if now - self._lidar_quality_mono <= 3.0 else {}
            active_sources = list(loc.get("active_scan_sources") or perc_data.get("active_scan_sources") or [])
            if not active_sources and (src.get("scan") or {}).get("fresh"):
                active_sources.append("fused_scan")
            front_lq = (lq.get("streams") or {}).get("front") if isinstance(lq.get("streams"), dict) else None
            slam_map = {
                "backend": str(loc.get("slam_backend") or "wheel_imu_local"),
                "engine": str(perc_data.get("engine") or lq.get("engine") or loc.get("perception_engine") or "python"),
                "mode": str(loc.get("mode") or "UNALIGNED"),
                "aligned": bool(loc.get("aligned")),
                "fast_livo2_active": bool(loc.get("fast_livo2_active")),
                "fast_livo2_cloud_fresh": bool(loc.get("fast_livo2_cloud_fresh")),
                "fast_livo2_ready": bool(lq.get("fast_livo2_ready")),
                "lidar_proc_ms": front_lq.get("proc_ms") if isinstance(front_lq, dict) else None,
                "map_proc_us": perc_data.get("map_proc_us"),
                "scan_proc_us": perc_data.get("scan_proc_us"),
                "map_hz": (src.get("map") or {}).get("rate_hz"),
                "scan_hz": (src.get("scan") or {}).get("rate_hz"),
            }

            odom_data = ((src.get("odom") or {}).get("data") or {}) if (src.get("odom") or {}).get("fresh") else {}
            vel_stationary = abs(float(odom_data.get("v") or 0.0)) < 0.03 and abs(float(odom_data.get("w") or 0.0)) < 0.05
            ox = odom_data.get("x")
            oy = odom_data.get("y")
            oyaw = odom_data.get("yaw")
            pose_moved = False
            if vel_stationary and all(isinstance(v, (int, float)) and math.isfinite(v) for v in (ox, oy, oyaw)):
                cur_pose = (float(ox), float(oy), float(oyaw))
                if self._stationary_anchor_pose is None:
                    self._stationary_anchor_pose = cur_pose
                else:
                    ax, ay, ayaw = self._stationary_anchor_pose
                    dyaw = abs(math.atan2(math.sin(cur_pose[2] - ayaw), math.cos(cur_pose[2] - ayaw)))
                    if math.hypot(cur_pose[0] - ax, cur_pose[1] - ay) > 0.025 or dyaw > 0.025:
                        pose_moved = True
            stationary = vel_stationary and not pose_moved
            if not stationary:
                if self._front_static_voxels or self._rear_static_voxels or self._front_sensor_voxels or self._depth_ema_disp:
                    self._front_static_voxels.clear()
                    self._rear_static_voxels.clear()
                    self._front_sensor_voxels.clear()
                    self._front_static_frames = 0
                    self._rear_static_frames = 0
                    self._front_sensor_frames = 0
                    self._front_stable_cache = None
                    self._rear_stable_cache = None
                    self._depth_ema_disp.clear()
                    self._depth_ema_hits.clear()
                    self._depth_ema_miss.clear()
                    self._depth_ema_frames = 0
                    self._depth_stable_grid = None
                self._stationary_anchor_pose = None
            self._stationary_state = stationary

            def _rosette_points(
                static_voxels: dict[tuple[int, int, int], list[float]],
                static_frames: int,
                ring: deque[tuple[float, list[list[float]]]],
                latest_pts: list[list[float]],
                limit: int,
                cached: list[list[float]] | None = None,
            ) -> list[list[float]]:
                if stationary and static_voxels:
                    if cached:
                        return cached
                    selected = self._select_stable_voxels(static_voxels, static_frames, limit)
                    if selected:
                        return selected
                if not stationary or len(ring) <= 1:
                    return _coprime_select(latest_pts, limit)
                merged: list[tuple[float, float, float]] = []
                for ts_m, frame_pts in ring:
                    if now - ts_m <= 0.65:
                        for pt in frame_pts:
                            merged.append((pt[0], pt[1], pt[2]))
                if not merged:
                    return _coprime_select(latest_pts, limit)
                return stratified_downsample_3d(merged, max_points=limit, voxel_m=0.045)

            cloud_3d: list[list[float | int]] = []
            cloud_3d_hi: list[list[float | int]] = []
            if f_fresh and self._front_lidar:
                for pt in (self._front_lidar.get("points_3d") or [])[:220]:
                    cloud_3d.append([pt[0], pt[1], pt[2], 0])
                for pt in _rosette_points(
                    self._front_static_voxels,
                    self._front_static_frames,
                    self._front_rosette_ring,
                    self._front_lidar.get("_pts_hi") or [],
                    4200,
                    self._front_stable_cache,
                ):
                    cloud_3d_hi.append([pt[0], pt[1], pt[2], 0])
            if r_fresh and self._rear_lidar:
                for pt in (self._rear_lidar.get("points_3d") or [])[:140]:
                    cloud_3d.append([pt[0], pt[1], pt[2], 1])
                for pt in _rosette_points(
                    self._rear_static_voxels,
                    self._rear_static_frames,
                    self._rear_rosette_ring,
                    self._rear_lidar.get("_pts_hi") or [],
                    2200,
                    self._rear_stable_cache,
                ):
                    cloud_3d_hi.append([pt[0], pt[1], pt[2], 1])
            if depth_fresh and self._depth:
                depth_src = self._depth_stable_grid if (stationary and self._depth_stable_grid is not None) else self._depth
                dep_pts = backproject_depth_points_3d(depth_src, max_points=650)
                for pt in dep_pts[:120]:
                    cloud_3d.append([pt[0], pt[1], pt[2], 2])
                for pt in dep_pts:
                    cloud_3d_hi.append([pt[0], pt[1], pt[2], 2])

            return {
                "embodiment": "lingao_orin_nx_wheeled",
                "body_frame": self._body_frame,
                "rgbd_cloud": rgbd_cloud,
                "colored_lidar_cloud": colored_lidar,
                "lidar_color_image": matched_image,
                "calibration_state": cal_state,
                "calibration": cal_lifecycle,
                "slam_map": slam_map,
                "active_scan_sources": active_sources,
                "semantic_observations": self._semantics.registered(src, now, self._semantic_now()),
                "perimeter_m": perimeter,
                "d435_sectors_m": (self._depth or {}).get("sectors_m") if depth_fresh else None,
                "cloud_3d": cloud_3d,
                "cloud_3d_b64": encode_tagged_points_3d_i16_b64(cloud_3d_hi),
                "rtk": self._rtk if rtk_fresh else loc.get("rtk"),
                "battery": self._battery if bat_fresh else None,
                "hotspots": {
                    "d435": {"fresh": rgb_fresh or depth_fresh or cloud_fresh, "rgb_fresh": rgb_fresh,
                             "depth_fresh": depth_fresh, "cloud_fresh": cloud_fresh,
                             "rgb_topic": self._rgb_topic, "depth_topic": self._depth_topic,
                             "cloud_topic": self._cloud_topics["rgbd_cloud"]},
                    "front_mid360": {"fresh": f_fresh, "topic": self._front_lidar_topic},
                    "rear_mid360": {"fresh": r_fresh, "topic": self._rear_lidar_topic},
                    "rtk": {"fresh": rtk_fresh, "topic": os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga")},
                    "imu": {"fresh": bool((src.get("imu") or {}).get("fresh")), "topic": (src.get("imu") or {}).get("topic", "/imu")},
                    "chassis": {"fresh": bool((src.get("odom") or {}).get("fresh")), "topic": (src.get("odom") or {}).get("topic", "/odom")},
                },
            }

    def frame_for_sensor(self, sensor_id: str, snap: dict[str, Any]) -> dict[str, Any]:
        """Return detailed live frame payload for a specific sensor popover."""
        if sensor_id not in VALID_SENSORS:
            raise ValueError(f"unknown sensor: {sensor_id}")
        now = time.monotonic()
        src = snap.get("sources") or {}
        summary = self.summary(snap)
        with self._lock:
            if sensor_id == "scene3d":
                return {
                    "sensor": "scene3d",
                    "body_frame": summary["body_frame"],
                    "rgbd_cloud": summary["rgbd_cloud"],
                    "colored_lidar_cloud": summary["colored_lidar_cloud"],
                    "calibration_state": summary["calibration_state"],
                    "active_scan_sources": summary["active_scan_sources"],
                    "perimeter_m": summary["perimeter_m"],
                    "cloud_3d": summary["cloud_3d"],
                    "extrinsics_nominal": {
                        "d435": {"xyz_m": [0.225, 0.0, 0.165], "rpy_deg": [0.0, 0.0, 0.0], "fov_deg": [86.0, 57.0]},
                        "front_mid360": {"xyz_m": [0.215, 0.0, 0.200], "rpy_deg": [0.0, 40.0, 0.0]},
                        "rear_mid360": {"xyz_m": [-0.170, 0.110, 0.250], "rpy_deg": [0.0, 0.0, 180.0]},
                        "rtk_antenna": {"xyz_m": [-0.140, -0.090, 0.340], "rpy_deg": [0.0, 0.0, 0.0]},
                        "safety_inflation_m": 0.08,
                    },
                }
            if sensor_id == "d435":
                d435 = summary["hotspots"]["d435"]
                cpp_active = self._cpp_data_plane_active_locked(now)
                rgb_out = (summary.get("rgb_preview") if cpp_active else self._rgb) if d435["rgb_fresh"] else None
                viz_age = round(now - self._cpp_viz[0], 2) if (cpp_active and self._cpp_viz is not None) else None
                return {
                    "sensor": "d435",
                    "label": "Intel RealSense D435 · RGB-D 视觉深度",
                    **d435,
                    "rgb_topic": self._rgb_topic or "/camera/camera/color/image_raw",
                    "depth_topic": self._depth_topic or "/camera/camera/aligned_depth_to_color/image_raw",
                    "rgb_age_s": viz_age if cpp_active else (round(now - self._rgb_mono, 2) if self._rgb else None),
                    "depth_age_s": viz_age if cpp_active else (round(now - self._depth_mono, 2) if self._depth else None),
                    "rgb": rgb_out,
                    "depth": self._depth if (not cpp_active and d435["depth_fresh"]) else None,
                    "calibration_state": summary["calibration_state"],
                }
            if sensor_id in ("front_mid360", "rear_mid360"):
                is_front = sensor_id == "front_mid360"
                cloud = self._front_lidar if is_front else self._rear_lidar
                peer_cloud = self._rear_lidar if is_front else self._front_lidar
                mono = self._front_lidar_mono if is_front else self._rear_lidar_mono
                topic = self._front_lidar_topic if is_front else self._rear_lidar_topic
                own_fresh = summary["hotspots"][sensor_id]["fresh"]
                if not summary["hotspots"]["rear_mid360" if is_front else "front_mid360"]["fresh"]:
                    peer_cloud = None
                public_polar = {k: v for k, v in cloud.items() if not k.startswith("_")} if cloud and own_fresh else None
                return {
                    "sensor": sensor_id,
                    "label": "DJI Livox Mid-360 · 前倾 +40° 主雷达" if is_front else "DJI Livox Mid-360 · 后向 180° 避障雷达",
                    "topic": topic,
                    "ip": "192.168.123.210" if is_front else "192.168.123.211",
                    "mount": {"xyz_m": [0.215, 0.0, 0.200], "pitch_deg": 40.0} if is_front else {"xyz_m": [-0.170, 0.110, 0.250], "yaw_deg": 180.0},
                    "age_s": round(now - mono, 2) if cloud else None,
                    "fresh": own_fresh,
                    "polar": public_polar,
                    "peer_points_3d": (peer_cloud or {}).get("points_3d") or [],
                    "peer_points_3d_b64": (peer_cloud or {}).get("points_3d_b64") or "",
                    "cloud_3d": summary["cloud_3d"],
                    "cloud_3d_b64": summary.get("cloud_3d_b64") or "",
                    "fused_scan": (src.get("scan") or {}).get("data") if (src.get("scan") or {}).get("fresh") else None,
                    "calibration_state": summary["calibration_state"],
                }
            if sensor_id == "rtk":
                loc = (self._loc_status or {}) if now - self._loc_mono <= 3.0 else {}
                fresh = summary["hotspots"]["rtk"]["fresh"]
                return {
                    "sensor": "rtk",
                    "label": "单天线 GPS-RTK · 双帧消漂基准",
                    "topic": os.environ.get("EDGE_RTK_TOPIC", "/rtk/gngga"),
                    "age_s": round(now - self._rtk_mono, 2) if self._rtk else None,
                    "fresh": fresh,
                    "rtk": self._rtk if fresh else None,
                    "alignment": {k: loc[k] for k in
                                  ("mode", "aligned", "drift_correction_m", "drift_yaw_deg") if k in loc},
                }
            if sensor_id == "imu":
                imu_src = src.get("imu") or {}
                return {
                    "sensor": "imu",
                    "label": "Jetson Orin NX · 惯导姿态与计算单元",
                    "topic": imu_src.get("topic", "/imu"),
                    "age_s": imu_src.get("age_s"),
                    "fresh": bool(imu_src.get("fresh")),
                    "rate_hz": imu_src.get("rate_hz") if imu_src.get("fresh") else None,
                    "imu": imu_src.get("data") if imu_src.get("fresh") else None,
                }
            odom_src = src.get("odom") or {}
            cmd_src = src.get("cmd") or {}
            return {
                "sensor": "chassis",
                "label": "LingAo 4WD 差速底盘",
                "topic": odom_src.get("topic", "/lingao/odom"),
                "age_s": odom_src.get("age_s"),
                "fresh": bool(odom_src.get("fresh")),
                "rate_hz": odom_src.get("rate_hz") if odom_src.get("fresh") else None,
                "odom": odom_src.get("data") if odom_src.get("fresh") else None,
                "cmd": cmd_src.get("data") if cmd_src.get("fresh") else None,
                "battery": summary["battery"],
                "battery_age_s": round(now - self._battery_mono, 2) if self._battery else None,
                "perimeter_m": summary["perimeter_m"],
            }
