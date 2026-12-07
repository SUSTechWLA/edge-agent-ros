"""Stage 2 Manual FAST-LIVO2 + GNSS HD Map Recorder, Geo-Rectified Compiler, and Publisher.

Supports the standard real-robot field workflow:
  Stage 1: Indoor sensor extrinsic + GNSS lever-arm calibration (`active_calibration.json`)
  Stage 2: Manual teleop FAST-LIVO2 + GPS indoor/outdoor trajectory & point-cloud collection -> HD map
  Stage 3: Cold-boot automatic FAST-LIVO2 + GPS relocalization & autonomous navigation
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time
from typing import Any, Iterable, Optional, Sequence
from urllib.request import Request, urlopen

from edge_contracts.calibration_registry import load_active_calibration, validate_active_calibration_record
from edge_contracts.hd_map_tiles import compile_fastlivo2_gnss_hd_map
from perception.slam_map_builder import load_colored_point_cloud


def _http_post_json(url: str, body: dict[str, Any], *, timeout_s: float = 15.0) -> dict[str, Any]:
    raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = Request(url, data=raw, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=timeout_s) as resp:
        reply = json.loads(resp.read(8 * 1024 * 1024))
    if not isinstance(reply, dict):
        raise ValueError("invalid_json_reply")
    return reply


def load_manual_collection_bundle(bundle_path: str | Path) -> dict[str, Any]:
    """Load either a JSON bundle or a JSONL live-recorded manual mapping log."""
    p = Path(bundle_path)
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("empty_manual_collection_bundle")
    if text.startswith("{") and p.suffix.lower() == ".json":
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("invalid_bundle_json")
        return data

    poses: list[dict[str, Any]] = []
    gnss: list[dict[str, Any]] = []
    waypoints: list[dict[str, Any]] = []
    points_3d: list[tuple[float, float, float]] = []
    meta: dict[str, Any] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        kind = row.get("kind")
        if kind == "pose":
            poses.append(row)
        elif kind == "gnss":
            gnss.append(row)
        elif kind == "waypoint":
            waypoints.append(row)
        elif kind == "cloud_sub" and isinstance(row.get("xyz"), list):
            for pt in row["xyz"]:
                if isinstance(pt, list) and len(pt) >= 3:
                    points_3d.append((float(pt[0]), float(pt[1]), float(pt[2])))
        elif kind == "meta":
            meta.update(row)
    return {
        "poses_odom": poses,
        "gnss_samples": gnss,
        "waypoints": waypoints,
        "points_livo_frame": points_3d,
        **meta,
    }


def build_manual_hd_publication_payload(
    *,
    poses_odom: Sequence[dict[str, Any]],
    gnss_samples: Sequence[dict[str, Any]],
    calibration_record_or_path: dict[str, Any] | str | Path | None,
    require_verified_calibration: bool = True,
    pcd_or_ply_path: str | Path | None = None,
    points_livo_frame: Iterable[tuple[float, float, float]] = (),
    source_sensor: str = "front_mid360",
    waypoints: Sequence[dict[str, Any]] = (),
    structures: Sequence[dict[str, Any]] = (),
    origin_lla: Optional[Sequence[float]] = None,
    map_id: str = "outdoor-fastlivo2-hd-map",
    operation_id: str = "manual_hd_map/publish/1",
    robot_id: str = "lingao-orin-nx",
    corridor_half_width_m: float = 1.80,
    tile_resolution_m: float = 0.15,
    locomotion_profile: str = "lingao_wheeled",
) -> dict[str, Any]:
    """Compile FAST-LIVO2 + GNSS manual collection into a `MapStore.publish`-ready payload."""
    cal_rec: Optional[dict[str, Any]] = None
    if isinstance(calibration_record_or_path, (str, Path)):
        raw_cal = json.loads(Path(calibration_record_or_path).read_bytes().decode("utf-8"))
        cal_rec = validate_active_calibration_record(raw_cal)
    elif isinstance(calibration_record_or_path, dict):
        cal_rec = validate_active_calibration_record(calibration_record_or_path)
    elif require_verified_calibration:
        raise ValueError("verified_stage1_calibration_required")

    pts_all: list[tuple[float, float, float]] = list(points_livo_frame)
    if pcd_or_ply_path is not None:
        colored = load_colored_point_cloud(pcd_or_ply_path, source_sensor=source_sensor, slam_eligible=True)
        pts_all.extend((x, y, z) for x, y, z, _, _, _ in colored)

    compiled = compile_fastlivo2_gnss_hd_map(
        poses_odom=poses_odom,
        gnss_samples=gnss_samples,
        calibration_record=cal_rec,
        require_verified_calibration=require_verified_calibration,
        points_livo_frame=pts_all,
        source_sensor=source_sensor,
        waypoints=waypoints,
        structures=structures,
        origin_lla=origin_lla,
        map_id=map_id,
        corridor_half_width_m=corridor_half_width_m,
        tile_resolution_m=tile_resolution_m,
        locomotion_profile=locomotion_profile,
    )

    return {
        "map_id": compiled["map_id"],
        "operation_id": operation_id,
        "robot_id": robot_id,
        "calibration_id": compiled["calibration_id"],
        "stamp_ns": compiled["stamp_ns"],
        "state": "COMPLETE",
        "reason": "fast_livo2_gnss_manual_hd_import",
        "grid": compiled["grid"],
        "semantic": compiled["semantic"],
        "avoid": [],
        "enu_origin": compiled["enu_origin"],
        "bounds": compiled["bounds"],
        "corridor_graph": True,
        "walk_graph": compiled["walk_graph"],
        "structures": compiled["structures"],
        "hd_tiles": compiled["hd_tiles"],
        "semantic_layers": compiled["semantic_layers"],
        "indoor_reloc_anchors": compiled["indoor_reloc_anchors"],
        **({"indoor_reloc_grid": compiled["indoor_reloc_grid"]} if compiled.get("indoor_reloc_grid") else {}),
        "rectification_summary": compiled["rectification_summary"],
    }


def publish_hd_map_to_services(
    payload: dict[str, Any],
    *,
    map_publish_url: str = "http://127.0.0.1:8138/publish",
    survey_register_url: Optional[str] = "http://127.0.0.1:8139/register-hd-map",
) -> dict[str, Any]:
    """Publish compiled HD map into durable `MapStore` and optionally promote it in `survey-session`."""
    pub_reply = _http_post_json(map_publish_url, payload)
    if pub_reply.get("status") != "ok":
        raise ValueError(f"map_store_publish_failed:{pub_reply}")
    reg_reply = None
    if survey_register_url:
        reg_reply = _http_post_json(
            survey_register_url,
            {
                "map_ref": pub_reply["map_ref"],
                "promote": True,
                "operation_id": payload["operation_id"]+"/register",
            },
        )
    return {
        "status": "ok",
        "map_ref": pub_reply["map_ref"],
        "rectification_summary": payload.get("rectification_summary"),
        "registered_in_session": reg_reply is not None,
        "session_reply": reg_reply,
    }


def _run_ros_recorder(args) -> None:
    import math
    import rclpy
    from nav_msgs.msg import Odometry
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import NavSatFix, PointCloud2
    from std_msgs.msg import String
    from perception.slam_gnss_bridge import extract_cloud_message_xyz

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    class ManualHdRecorderNode(Node):
        def __init__(self):
            super().__init__("edge_manual_hd_recorder")
            self.handle = out_path.open("w", encoding="utf-8")
            self.last_pose_xy = None
            self.last_cloud_mono = 0.0
            self.pose_count = 0
            self.gnss_count = 0
            self._write({"kind": "meta", "started_unix": round(time.time(), 3), "odom_topic": args.odom_topic})
            self.create_subscription(Odometry, args.odom_topic, self.on_odom, qos_profile_sensor_data)
            self.create_subscription(String, args.rtk_topic, self.on_rtk, 10)
            if args.navsatfix_topic:
                self.create_subscription(NavSatFix, args.navsatfix_topic, self.on_navsat, qos_profile_sensor_data)
            if args.cloud_topic:
                self.create_subscription(PointCloud2, args.cloud_topic, self.on_cloud, qos_profile_sensor_data)

        def _write(self, obj: dict[str, Any]) -> None:
            self.handle.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.handle.flush()

        def on_odom(self, msg: Odometry) -> None:
            p = msg.pose.pose.position
            q = msg.pose.pose.orientation
            yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
            if not all(math.isfinite(v) for v in (p.x, p.y, p.z, yaw)):
                return
            if self.last_pose_xy is not None and math.hypot(p.x - self.last_pose_xy[0], p.y - self.last_pose_xy[1]) < 0.08:
                return
            self.last_pose_xy = (p.x, p.y)
            self.pose_count += 1
            self._write({
                "kind": "pose",
                "stamp_s": round(time.time(), 4),
                "x": round(p.x, 4),
                "y": round(p.y, 4),
                "z": round(p.z, 4),
                "yaw": round(yaw, 5),
            })

        def on_rtk(self, msg: String) -> None:
            self.gnss_count += 1
            self._write({"kind": "gnss", "stamp_s": round(time.time(), 4), "gngga_json": msg.data})

        def on_navsat(self, msg: NavSatFix) -> None:
            if msg.status.status < 0:
                return
            self.gnss_count += 1
            self._write({
                "kind": "gnss",
                "stamp_s": round(time.time(), 4),
                "latitude": float(msg.latitude),
                "longitude": float(msg.longitude),
                "altitude": float(msg.altitude),
                "fix_quality": 4 if msg.status.status >= 2 else 2,
            })

        def on_cloud(self, msg: PointCloud2) -> None:
            mono = time.monotonic()
            if (mono - self.last_cloud_mono) < 0.5:
                return
            self.last_cloud_mono = mono
            pts = extract_cloud_message_xyz(msg, max_points=1200)
            if pts:
                self._write({
                    "kind": "cloud_sub",
                    "stamp_s": round(time.time(), 4),
                    "xyz": [[round(x, 3), round(y, 3), round(z, 3)] for x, y, z in pts],
                })

    rclpy.init()
    node = ManualHdRecorderNode()
    try:
        end_t = time.monotonic() + args.duration_s if args.duration_s > 0 else float("inf")
        while rclpy.ok() and time.monotonic() < end_t:
            rclpy.spin_once(node, timeout_sec=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        node.handle.close()
        node.destroy_node()
        rclpy.try_shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    rec = sub.add_parser("record", help="Record live FAST-LIVO2 odom + GPS + front cloud during manual teleop")
    rec.add_argument("--output", required=True)
    rec.add_argument("--odom-topic", default="/aft_mapped_to_init")
    rec.add_argument("--rtk-topic", default="/rtk/gngga")
    rec.add_argument("--navsatfix-topic", default="")
    rec.add_argument("--cloud-topic", default="/cloud_registered")
    rec.add_argument("--duration-s", type=float, default=0.0)

    comp = sub.add_parser("compile", help="Compile recorded bundle + PCD + Stage 1 calibration into HD map")
    comp.add_argument("--input", required=True)
    comp.add_argument("--pcd", default="")
    comp.add_argument("--calibration", default="/var/lib/edge-calibration/active_calibration.json")
    comp.add_argument("--allow-uncalibrated", action="store_true")
    comp.add_argument("--map-id", default="outdoor-fastlivo2-hd-map")
    comp.add_argument("--robot-id", default="lingao-orin-nx")
    comp.add_argument("--output-json", default="")
    comp.add_argument("--publish-url", default="")
    comp.add_argument("--register-url", default="")

    args = parser.parse_args()
    if args.cmd == "record":
        _run_ros_recorder(args)
        return

    bundle = load_manual_collection_bundle(args.input)
    cal = load_active_calibration(args.calibration) if args.calibration else None
    payload = build_manual_hd_publication_payload(
        poses_odom=bundle["poses_odom"],
        gnss_samples=bundle["gnss_samples"],
        calibration_record_or_path=cal,
        require_verified_calibration=not args.allow_uncalibrated,
        pcd_or_ply_path=args.pcd or None,
        points_livo_frame=bundle.get("points_livo_frame") or (),
        waypoints=bundle.get("waypoints") or (),
        structures=bundle.get("structures") or (),
        origin_lla=bundle.get("origin_lla"),
        map_id=args.map_id,
        operation_id=f"{args.map_id}/manual-publish/{int(time.time())}",
        robot_id=args.robot_id,
    )
    if args.output_json:
        Path(args.output_json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.publish_url:
        res = publish_hd_map_to_services(
            payload,
            map_publish_url=args.publish_url,
            survey_register_url=args.register_url or None,
        )
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(json.dumps({"status": "compiled", "map_id": payload["map_id"], "summary": payload["rectification_summary"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
