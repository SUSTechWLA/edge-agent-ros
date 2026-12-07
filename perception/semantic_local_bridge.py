"""Low-rate local obstacle perception & global semantic observation router plugin (SDD-079).

Architecture invariants:
  1. Pure deterministic routing & LiDAR dynamic-cluster tracking have ZERO top-level `rclpy` imports.
  2. Obeys SDD-078 zero-high-frequency-Python rule: the optional ROS 2 runtime node ONLY polls
     `/dev/shm/edge_perception_viz.json` at 1-2 Hz and throttled `/scan` (never 30 Hz raw RGB/Depth
     or 519 KB PointCloud2 streams).
  3. Hard dual-stream isolation:
     - Dynamic / transient / local-hazard detections (`person`, `cart`, `glass_door`, `wet_floor`,
       `stairs_down`, `drop_off`, moving LiDAR clusters) go EXCLUSIVELY to short-TTL
       `/edge/perception/local_obstacles` (`persist_to_global_map=False`).
     - Static persistent facilities/landmarks (`charging_dock`, `meeting_room`, `fire_hydrant`,
       `elevator`, `exit`, OCR doorplates) go to `/edge/semantic/observation` for multi-view
       global `HierarchicalSceneGraph` confirmation.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
import signal
import time
from typing import Any, Protocol

from edge_contracts.local_perception import (
    LOCAL_HAZARD_PROFILES,
    LaserClusterTracker,
    LocalObstacleLayer,
    evaluate_local_avoidance,
)
from edge_contracts.scene_graph import (
    canonical_category,
    is_dynamic_transient,
    is_fungible_category,
)

# Categories that belong exclusively to short-TTL local avoidance (never global persistent map).
LOCAL_ONLY_HAZARD_CATEGORIES: frozenset[str] = frozenset({
    "glass_door",
    "glass_wall",
    "stairs_down",
    "drop_off",
    "wet_floor",
    "cable",
    "static_obstacle",
})


@dataclass
class VisualDetection:
    """Single detection emitted by any pluggable visual/OCR/VLM detector backend."""

    label: str
    anchor_xy: tuple[float, float]
    confidence: float
    stamp_s: float
    category: str | None = None
    radius_m: float = 0.30
    vx_mps: float = 0.0
    vy_mps: float = 0.0
    ocr_text: str | None = None
    aliases: list[str] = field(default_factory=list)
    attributes: list[str] = field(default_factory=list)
    building: str | None = None
    floor: str | None = None
    zone: str | None = None
    zone_label: str | None = None
    environment: str | None = None
    source_kind: str = "local_visual_detector"
    evidence_ref: str | None = None
    image_sha256: str | None = None


class VisualDetectorBackend(Protocol):
    """Hot-pluggable low-rate visual/OCR/VLM detector interface consuming /dev/shm preview snapshots."""

    name: str

    def detect(
        self,
        viz_snapshot: dict[str, Any],
        robot_pose: tuple[float, float, float],
        stamp_s: float,
    ) -> list[VisualDetection]:
        ...


class NullVisualBackend:
    """Default zero-dependency backend: relies solely on deterministic LiDAR cluster tracking."""

    name = "none"

    def detect(
        self,
        viz_snapshot: dict[str, Any],
        robot_pose: tuple[float, float, float],
        stamp_s: float,
    ) -> list[VisualDetection]:
        return []


class OfflineFacilitySignBackend:
    """Offline board-local facility & doorplate OCR/fiducial detector consuming registered depth + intrinsics."""

    name = "offline_facility_sign_ocr"

    def __init__(
        self,
        *,
        tag_catalog: dict[str, dict[str, Any]] | None = None,
        min_confidence: float = 0.75,
        min_depth_m: float = 0.25,
        max_depth_m: float = 10.0,
        max_stamp_skew_s: float = 0.60,
    ) -> None:
        self.tag_catalog: dict[str, dict[str, Any]] = dict(tag_catalog or {})
        self.min_confidence = float(min_confidence)
        self.min_depth_m = float(min_depth_m)
        self.max_depth_m = float(max_depth_m)
        self.max_stamp_skew_s = float(max_stamp_skew_s)

    def _project_detection_xy(
        self,
        raw: dict[str, Any],
        viz_snapshot: dict[str, Any],
        robot_pose: tuple[float, float, float],
    ) -> tuple[float, float] | None:
        rx, ry, ryaw = float(robot_pose[0]), float(robot_pose[1]), float(robot_pose[2])
        cos_r, sin_r = math.cos(ryaw), math.sin(ryaw)

        anchor = raw.get("anchor_xy")
        if isinstance(anchor, (list, tuple)) and len(anchor) >= 2:
            wx, wy = float(anchor[0]), float(anchor[1])
            if math.isfinite(wx) and math.isfinite(wy):
                return (wx, wy)

        body_xy = raw.get("body_xy")
        if isinstance(body_xy, (list, tuple)) and len(body_xy) >= 2:
            bx, by = float(body_xy[0]), float(body_xy[1])
            if math.isfinite(bx) and math.isfinite(by):
                dist = math.hypot(bx, by)
                if self.min_depth_m <= dist <= self.max_depth_m:
                    return (rx + cos_r * bx - sin_r * by, ry + sin_r * bx + cos_r * by)
            return None

        uv = raw.get("pixel_uv")
        depth_m = raw.get("depth_m")
        intr = raw.get("camera_intrinsics") or viz_snapshot.get("camera_intrinsics")
        if (
            isinstance(uv, (list, tuple))
            and len(uv) >= 2
            and isinstance(depth_m, (int, float))
            and math.isfinite(float(depth_m))
            and self.min_depth_m <= float(depth_m) <= self.max_depth_m
            and isinstance(intr, dict)
        ):
            fx = float(intr.get("fx", 0.0))
            cx = float(intr.get("cx", 0.0))
            if fx > 1.0 and math.isfinite(fx) and math.isfinite(cx):
                u = float(uv[0])
                z_cam = float(depth_m)
                x_cam_right = (u - cx) * z_cam / fx
                ext = raw.get("extrinsic_base_cam") or viz_snapshot.get("extrinsic_base_cam") or {}
                tx = float(ext.get("tx", 0.0))
                ty = float(ext.get("ty", 0.0))
                cam_yaw = float(ext.get("yaw", 0.0))
                # Optical frame (Z forward, X right) -> ROS base frame (X forward, Y left)
                bx_local = z_cam
                by_local = -x_cam_right
                cb, sb = math.cos(cam_yaw), math.sin(cam_yaw)
                bx = tx + cb * bx_local - sb * by_local
                by = ty + sb * bx_local + cb * by_local
                return (rx + cos_r * bx - sin_r * by, ry + sin_r * bx + cos_r * by)
        return None

    def detect(
        self,
        viz_snapshot: dict[str, Any],
        robot_pose: tuple[float, float, float],
        stamp_s: float,
    ) -> list[VisualDetection]:
        if not isinstance(viz_snapshot, dict):
            return []
        snap_stamp = viz_snapshot.get("stamp_s")
        img_sha = str(viz_snapshot.get("image_sha256") or "")
        if (type(snap_stamp) not in (int, float) or not math.isfinite(snap_stamp) or snap_stamp <= 0
                or not math.isfinite(stamp_s) or abs(stamp_s - snap_stamp) > self.max_stamp_skew_s
                or len(img_sha) != 64 or any(c not in "0123456789abcdef" for c in img_sha)):
            return []
        det_stamp = float(snap_stamp)
        raw_items: list[dict[str, Any]] = []
        for key in ("facility_detections", "ocr_signs", "fiducial_detections"):
            seq = viz_snapshot.get(key)
            if isinstance(seq, list):
                raw_items.extend(x for x in seq if isinstance(x, dict))

        outputs: list[VisualDetection] = []
        for idx, item in enumerate(raw_items):
            conf = float(item.get("confidence", 0.0)) if isinstance(item.get("confidence"), (int, float)) else 0.0
            if not math.isfinite(conf) or conf < self.min_confidence:
                continue
            tag_key = str(item.get("tag_id") or item.get("ocr_text") or "").strip()
            catalog_entry = self.tag_catalog.get(tag_key, {}) if tag_key else {}
            label = str(item.get("label") or catalog_entry.get("label") or "").strip()
            if not label:
                continue
            xy_world = self._project_detection_xy(item, viz_snapshot, robot_pose)
            if xy_world is None:
                continue
            ocr_text = item.get("ocr_text") or catalog_entry.get("ocr_text")
            category = item.get("category") or catalog_entry.get("category") or canonical_category(label)
            ev_seed = {
                "img": img_sha,
                "idx": idx,
                "label": label,
                "ocr": ocr_text,
            }
            ev_ref = hashlib.sha256(json.dumps(ev_seed, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
            outputs.append(
                VisualDetection(
                    label=label,
                    anchor_xy=xy_world,
                    confidence=conf,
                    stamp_s=det_stamp,
                    category=str(category) if category else None,
                    ocr_text=str(ocr_text) if ocr_text else None,
                    aliases=list(item.get("aliases") or catalog_entry.get("aliases") or []),
                    attributes=list(item.get("attributes") or catalog_entry.get("attributes") or []),
                    building=item.get("building") or catalog_entry.get("building"),
                    floor=item.get("floor") or catalog_entry.get("floor"),
                    zone=item.get("zone") or catalog_entry.get("zone"),
                    zone_label=item.get("zone_label") or catalog_entry.get("zone_label"),
                    environment=item.get("environment") or catalog_entry.get("environment"),
                    source_kind=str(item.get("source_kind") or "offline_facility_ocr"),
                    evidence_ref=ev_ref,
                    image_sha256=img_sha,
                )
            )
        return outputs


class SemanticObservationRouter:
    """Deterministic dual-stream router isolating local avoidance from global persistent semantics."""

    def __init__(
        self,
        *,
        frame: str = "odom",
        source_id: str = "edge_semantic_local_bridge",
        visual_backend: VisualDetectorBackend | None = None,
        local_ttl_s: float = 2.0,
        dynamic_speed_mps: float = 0.20,
    ) -> None:
        self.frame = frame
        self.source_id = source_id
        self.visual_backend: VisualDetectorBackend = visual_backend or NullVisualBackend()
        self.tracker = LaserClusterTracker(
            dynamic_speed_mps=dynamic_speed_mps,
            track_ttl_s=local_ttl_s,
            frame=frame,
        )
        self.local_layer = LocalObstacleLayer(default_ttl_s=local_ttl_s)
        self._vis_seq = 0

    def process_scan(
        self,
        *,
        ranges: list[float],
        angle_min: float,
        angle_increment: float,
        range_min: float,
        range_max: float,
        robot_pose: tuple[float, float, float],
        stamp_s: float,
        robot_vx_mps: float = 0.0,
    ) -> dict[str, Any]:
        """Update deterministic LiDAR obstacle tracks and compute current local avoidance advice."""
        tracks = self.tracker.update_from_scan(
            ranges=ranges,
            angle_min=angle_min,
            angle_increment=angle_increment,
            range_min=range_min,
            range_max=range_max,
            robot_pose=robot_pose,
            stamp_s=stamp_s,
        )
        for tr in tracks:
            self.local_layer.upsert(tr)
        return self.build_local_payload(robot_pose=robot_pose, stamp_s=stamp_s, robot_vx_mps=robot_vx_mps)

    def process_visual_detections(
        self,
        detections: list[VisualDetection],
        *,
        robot_pose: tuple[float, float, float],
        stamp_s: float,
        robot_vx_mps: float = 0.0,
    ) -> dict[str, Any]:
        """Strictly partition visual/OCR detections into local-only hazards vs global static observations."""
        global_observations: list[dict[str, Any]] = []
        routed_local: list[dict[str, Any]] = []
        rx, ry, ryaw = float(robot_pose[0]), float(robot_pose[1]), float(robot_pose[2])

        for det in detections:
            if not (math.isfinite(det.anchor_xy[0]) and math.isfinite(det.anchor_xy[1]) and math.isfinite(det.confidence)):
                continue
            if det.confidence < 0.50 or math.hypot(det.anchor_xy[0] - rx, det.anchor_xy[1] - ry) > 12.0:
                continue
            cat = canonical_category(det.category or det.label)

            # Hard isolation rule: dynamic transient OR local-only hazards NEVER enter global map.
            if is_dynamic_transient(cat) or is_dynamic_transient(det.label) or cat in LOCAL_ONLY_HAZARD_CATEGORIES:
                self._vis_seq += 1
                tid = f"vis-{cat or 'hazard'}-{self._vis_seq:05d}"
                obs = self.local_layer.upsert_visual_hazard(
                    track_id=tid,
                    category=cat if cat in LOCAL_HAZARD_PROFILES else "static_obstacle",
                    x_m=det.anchor_xy[0],
                    y_m=det.anchor_xy[1],
                    radius_m=det.radius_m,
                    stamp_s=det.stamp_s if det.stamp_s > 0 else stamp_s,
                    vx_mps=det.vx_mps,
                    vy_mps=det.vy_mps,
                    confidence=det.confidence,
                    source_kind=det.source_kind,
                    frame=self.frame,
                )
                routed_local.append(obs.to_dict())
                continue

            # Static persistent landmark / facility -> emit structured global semantic observation.
            ev_meta = {
                "label": det.label,
                "category": cat,
                "ocr_text": det.ocr_text,
                "point": [round(float(det.anchor_xy[0]), 4), round(float(det.anchor_xy[1]), 4)],
                "pose": [round(rx, 4), round(ry, 4), round(ryaw, 4)],
                "stamp_s": round(float(det.stamp_s if det.stamp_s > 0 else stamp_s), 6),
                "backend": self.visual_backend.name,
            }
            ev_ref = det.evidence_ref
            if not (isinstance(ev_ref, str) and len(ev_ref) == 64):
                ev_ref = hashlib.sha256(json.dumps(ev_meta, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
            g_obs: dict[str, Any] = {
                "frame": self.frame,
                "source_id": f"{self.source_id}:{self.visual_backend.name}",
                "source_kind": det.source_kind,
                "label": det.label,
                "category": cat or "landmark",
                "fungible": is_fungible_category(cat),
                "stamp_s": float(det.stamp_s if det.stamp_s > 0 else stamp_s),
                "pose": [round(rx, 4), round(ry, 4), round(ryaw, 4)],
                "point": [round(float(det.anchor_xy[0]), 4), round(float(det.anchor_xy[1]), 4)],
                "confidence": round(max(0.0, min(1.0, float(det.confidence))), 4),
                "evidence_ref": ev_ref,
            }
            if det.ocr_text:
                g_obs["ocr_text"] = det.ocr_text
            if det.image_sha256:
                g_obs["image_sha256"] = det.image_sha256
            if det.aliases:
                g_obs["aliases"] = list(det.aliases[:16])
            if det.attributes:
                g_obs["attributes"] = list(det.attributes[:16])
            for k, val in (
                ("building", det.building),
                ("floor", det.floor),
                ("zone", det.zone),
                ("zone_label", det.zone_label),
                ("environment", det.environment),
            ):
                if val:
                    g_obs[k] = val
            global_observations.append(g_obs)

        local_payload = self.build_local_payload(robot_pose=robot_pose, stamp_s=stamp_s, robot_vx_mps=robot_vx_mps)
        return {
            "local_payload": local_payload,
            "routed_local": routed_local,
            "global_observations": global_observations,
        }

    def process_viz_shm_snapshot(
        self,
        viz_snapshot: dict[str, Any],
        *,
        robot_pose: tuple[float, float, float],
        stamp_s: float,
        robot_vx_mps: float = 0.0,
    ) -> dict[str, Any]:
        """Run pluggable low-rate visual backend on /dev/shm preview snapshot and partition outputs."""
        dets = self.visual_backend.detect(viz_snapshot, robot_pose, stamp_s)
        return self.process_visual_detections(dets, robot_pose=robot_pose, stamp_s=stamp_s, robot_vx_mps=robot_vx_mps)

    def build_local_payload(
        self,
        *,
        robot_pose: tuple[float, float, float],
        stamp_s: float,
        robot_vx_mps: float = 0.0,
    ) -> dict[str, Any]:
        active = self.local_layer.active(stamp_s)
        advice = evaluate_local_avoidance(active, robot_pose=robot_pose, robot_vx_mps=robot_vx_mps)
        return {
            "schema_version": 1,
            "frame": self.frame,
            "stamp_s": round(float(stamp_s), 4),
            "visual_backend": self.visual_backend.name,
            "persist_to_global_map": False,
            "avoidance": advice,
            "obstacles": [o.to_dict() for o in active],
        }


def run_ros_node(argv: list[str] | None = None) -> int:
    """Low-rate ROS 2 plugin runner (zero raw high-frequency image/PointCloud2 subscriptions)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frame", default="odom")
    parser.add_argument("--pose-topic", default="/edge/perception/pose")
    parser.add_argument("--scan-topic", default="/scan")
    parser.add_argument("--viz-shm-path", default="/dev/shm/edge_perception_viz.json")
    parser.add_argument("--local-out-topic", default="/edge/perception/local_obstacles")
    parser.add_argument("--global-out-topic", default="/edge/semantic/observation")
    parser.add_argument("--scan-hz", type=float, default=5.0)
    parser.add_argument("--visual-hz", type=float, default=1.5)
    parser.add_argument("--visual-backend", choices=("none", "offline_facility_sign"),
                        default=os.getenv("EDGE_VISUAL_BACKEND", "none"))
    parser.add_argument("--facility-catalog", default=os.getenv("EDGE_FACILITY_CATALOG", ""))
    args = parser.parse_args(argv)

    import rclpy
    from nav_msgs.msg import Odometry
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String

    stopping = False

    def _sig(_s, _f):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)

    rclpy.init(args=[])
    node = rclpy.create_node("edge_semantic_local_bridge")
    local_pub = node.create_publisher(String, args.local_out_topic, 10)
    global_pub = node.create_publisher(String, args.global_out_topic, 10)

    v_backend: VisualDetectorBackend | None = None
    if args.visual_backend == "offline_facility_sign":
        cat_data = {}
        if args.facility_catalog and os.path.isfile(args.facility_catalog):
            with open(args.facility_catalog, "rb") as cf:
                cat_data = json.loads(cf.read().decode("utf-8"))
        v_backend = OfflineFacilitySignBackend(tag_catalog=cat_data)
    router = SemanticObservationRouter(frame=args.frame, visual_backend=v_backend)
    latest_pose: list[tuple[float, float, float, float] | None] = [None]
    last_scan_mono = [0.0]
    scan_period = 1.0 / max(1.0, min(10.0, float(args.scan_hz)))

    def _on_pose(msg: Odometry) -> None:
        p = msg.pose.pose.position
        q = msg.pose.pose.orientation
        yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
        latest_pose[0] = (float(p.x), float(p.y), float(yaw), float(msg.twist.twist.linear.x))

    def _on_scan(msg: LaserScan) -> None:
        now = time.monotonic()
        if (now - last_scan_mono[0]) < scan_period or latest_pose[0] is None:
            return
        last_scan_mono[0] = now
        rx, ry, ryaw, rvx = latest_pose[0]
        stamp_s = msg.header.stamp.sec + msg.header.stamp.nanosec * 1e-9
        if stamp_s <= 0.0:
            stamp_s = time.time()
        payload = router.process_scan(
            ranges=list(msg.ranges),
            angle_min=float(msg.angle_min),
            angle_increment=float(msg.angle_increment),
            range_min=float(msg.range_min),
            range_max=float(msg.range_max),
            robot_pose=(rx, ry, ryaw),
            stamp_s=stamp_s,
            robot_vx_mps=rvx,
        )
        local_pub.publish(String(data=json.dumps(payload, ensure_ascii=False, separators=(",", ":"))))

    def _on_visual_timer() -> None:
        if latest_pose[0] is None or not args.viz_shm_path or not os.path.isfile(args.viz_shm_path):
            return
        try:
            with open(args.viz_shm_path, "rb") as fh:
                snap = json.loads(fh.read().decode("utf-8"))
        except (OSError, ValueError):
            return
        rx, ry, ryaw, rvx = latest_pose[0]
        res = router.process_viz_shm_snapshot(snap, robot_pose=(rx, ry, ryaw), stamp_s=time.time(), robot_vx_mps=rvx)
        for g_obs in res["global_observations"]:
            global_pub.publish(String(data=json.dumps(g_obs, ensure_ascii=False, separators=(",", ":"))))
        if res["routed_local"]:
            local_pub.publish(String(data=json.dumps(res["local_payload"], ensure_ascii=False, separators=(",", ":"))))

    node.create_subscription(Odometry, args.pose_topic, _on_pose, qos_profile_sensor_data)
    node.create_subscription(LaserScan, args.scan_topic, _on_scan, qos_profile_sensor_data)
    node.create_timer(1.0 / max(0.2, min(3.0, float(args.visual_hz))), _on_visual_timer)

    try:
        while rclpy.ok() and not stopping:
            rclpy.spin_once(node, timeout_sec=0.05)
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_ros_node())
