"""SLAM-agnostic ROS 2 computation graph inspector, QoS/Service/TF readiness probe (SDD-069).

Allows Edge Agent and field operators to inspect live ROS 2 nodes, topic publishers,
QoS reliability/durability compatibility, critical services, TF links, and active
SLAM/odometry backends without coupling planning or mission logic to any specific
SLAM implementation (e.g. FAST-LIVO2, LIO-SAM, RTAB-Map, SLAM Toolbox, or wheel-IMU).
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import time
from typing import Any

from ros_adapter.contract import load_embodiment_manifest
from ros_adapter.slam_adapter import (
    create_slam_adapter,
    load_builtin_slam_manifests,
    normalize_localization_mode,
)

DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parent / "manifests" / "lingao_orin_nx_wheeled.json"


KNOWN_SLAM_NODE_SIGNATURES: dict[str, tuple[str, ...]] = {
    "fast_livo2": ("laserMapping", "fast_livo", "livo_mapping", "livox_repub"),
    "lio_sam": ("lio_sam_imuPreintegration", "lio_sam_mapOptimization", "lio_sam_imageProjection"),
    "rtabmap": ("rtabmap", "rgbd_odometry", "icp_odometry"),
    "cartographer": ("cartographer_node", "cartographer_occupancy_grid_node"),
    "slam_toolbox": ("slam_toolbox", "async_slam_toolbox_node", "sync_slam_toolbox_node"),
    "hdl_graph_slam": ("hdl_graph_slam_nodelet", "scan_matching_odometry_nodelet"),
    "wheel_imu_local": ("edge_perception",),
}


def normalize_qos_label(value: Any) -> str:
    text = str(value).upper()
    if "BEST_EFFORT" in text:
        return "BEST_EFFORT"
    if "RELIABLE" in text:
        return "RELIABLE"
    if "TRANSIENT_LOCAL" in text:
        return "TRANSIENT_LOCAL"
    if "VOLATILE" in text:
        return "VOLATILE"
    return text.rsplit(".", 1)[-1]


def qos_compatible(pub_reliability: str, pub_durability: str, sub_reliability: str, sub_durability: str) -> tuple[bool, str]:
    """Return ROS 2 DDS RxO (Requested vs Offered) compatibility verdict."""
    pr = normalize_qos_label(pub_reliability)
    pd = normalize_qos_label(pub_durability)
    sr = normalize_qos_label(sub_reliability)
    sd = normalize_qos_label(sub_durability)
    if pr == "BEST_EFFORT" and sr == "RELIABLE":
        return False, "reliability_mismatch_best_effort_pub_cannot_feed_reliable_sub"
    if pd == "VOLATILE" and sd == "TRANSIENT_LOCAL":
        return False, "durability_mismatch_volatile_pub_cannot_feed_transient_local_sub"
    return True, "ok"


def detect_active_slam_backend(
    node_names: list[str],
    topics: dict[str, dict],
    localization_status: dict | None = None,
) -> dict:
    """Identify which SLAM/odometry family is active without hardcoding planner branches."""
    explicit = (localization_status or {}).get("slam_backend")
    if isinstance(explicit, str) and explicit and explicit != "auto":
        return {
            "backend": explicit,
            "detection_source": "localization_status_topic",
            "matched_nodes": [],
        }
    lower_map = {n.strip("/").lower(): n for n in node_names}
    builtin = load_builtin_slam_manifests()
    # Check builtin SlamManifest node signatures first, then extended legacy table
    for slam_id, spec in builtin.items():
        matched = [
            orig
            for low, orig in lower_map.items()
            if any(pat.lower() in low for pat in spec.get("node_signatures", []))
        ]
        if matched:
            return {
                "backend": slam_id,
                "family": spec["family"],
                "detection_source": "slam_manifest_node_signature",
                "matched_nodes": sorted(matched),
                "manifest_sha256": spec["manifest_sha256"],
            }
    for family, patterns in KNOWN_SLAM_NODE_SIGNATURES.items():
        matched = [
            orig
            for low, orig in lower_map.items()
            if any(pat.lower() in low for pat in patterns)
        ]
        if matched:
            return {
                "backend": family,
                "detection_source": "ros_graph_node_signature",
                "matched_nodes": sorted(matched),
            }
    if any(t in topics and topics[t].get("publisher_count", 0) > 0 for t in ("/aft_mapped_to_init", "/Odometry", "/lio_sam/mapping/odometry")):
        return {
            "backend": "external_lidar_inertial_slam",
            "family": "lidar_inertial_tight",
            "detection_source": "standard_odometry_topic",
            "matched_nodes": [],
        }
    if any(t in topics and topics[t].get("publisher_count", 0) > 0 for t in ("/edge/perception/pose", "/odom", "/lingao/odom")):
        return {
            "backend": "generic_ros_odometry",
            "family": "wheel_imu_local",
            "detection_source": "standard_odometry_topic",
            "matched_nodes": [],
        }
    return {
        "backend": "none_detected",
        "detection_source": "none",
        "matched_nodes": [],
    }


def evaluate_ros_graph_readiness(
    snapshot: dict,
    *,
    manifest: dict | None = None,
    slam_manifest: dict | None = None,
    require_map_topic: bool = True,
    require_tf: bool = False,
    require_semantic_topic: str | None = None,
) -> dict:
    """Evaluate a normalized ROS 2 graph snapshot against Edge Agent's adapter & SLAM contracts."""
    nodes = list(snapshot.get("nodes") or [])
    topics = dict(snapshot.get("topics") or {})
    services = dict(snapshot.get("services") or {})
    tf_links = [tuple(edge) for edge in (snapshot.get("tf_links") or ()) if len(edge) >= 2]
    loc_status = snapshot.get("localization_status")
    endpoints = (manifest or {}).get("ros_endpoints") or {
        "command": "/edge/cmd_vel_raw",
        "safe_command": "/cmd_vel",
        "odometry": "/odom",
        "scan": "/scan",
        "stop": "/edge/stop",
        "status": "/edge/adapter/status",
    }

    issues: list[dict] = []
    topic_checks: dict[str, dict] = {}

    slam = detect_active_slam_backend(nodes, topics, loc_status)
    resolved_slam_manifest = slam_manifest
    if resolved_slam_manifest is None:
        builtin = load_builtin_slam_manifests()
        resolved_slam_manifest = builtin.get(slam.get("backend", ""))
    slam_ep = (resolved_slam_manifest or {}).get("ros_endpoints") or {}
    slam_adapter_summary = None
    if resolved_slam_manifest is not None:
        adapter_obj = create_slam_adapter(resolved_slam_manifest)
        adapter_obj.start()
        slam_adapter_summary = adapter_obj.health_snapshot()

    # 1. Check sensor & pose topics (at least one of embodiment/slam/standard odom must have a publisher)
    odom_candidates = list(
        dict.fromkeys(
            x
            for x in (
                slam_ep.get("odometry"),
                endpoints.get("odometry", "/odom"),
                "/edge/perception/pose",
                "/lingao/odom",
            )
            if x
        )
    )
    active_odom = [t for t in odom_candidates if topics.get(t, {}).get("publisher_count", 0) > 0]
    if not active_odom:
        issues.append({
            "severity": "error",
            "category": "missing_publisher",
            "topic": odom_candidates[0],
            "detail": f"未检测到里程计/位姿发布者（候选：{', '.join(odom_candidates)}）",
        })
    topic_checks["odometry"] = {"candidates": odom_candidates, "active": active_odom}

    scan_topic = endpoints.get("scan", "/scan")
    scan_info = topics.get(scan_topic, {})
    if scan_info.get("publisher_count", 0) <= 0:
        issues.append({
            "severity": "error",
            "category": "missing_publisher",
            "topic": scan_topic,
            "detail": f"避障激光话题 {scan_topic} 无活跃发布者（实车双 MID-360 请确认 slam-gnss-bridge --fuse-mid360-scan 已启动）",
        })
    topic_checks["scan"] = {"topic": scan_topic, "publisher_count": scan_info.get("publisher_count", 0)}

    if require_semantic_topic:
        info = topics.get(require_semantic_topic, {})
        count, types = info.get("publisher_count", 0), info.get("types", [])
        topic_checks["semantic_observation"] = {"topic": require_semantic_topic, "publisher_count": count, "types": types}
        if count != 1 or set(types) != {"std_msgs/msg/String"}:
            issues.append({"severity": "error", "category": "semantic_observation_source_unavailable",
                           "topic": require_semantic_topic, "detail": "语义观测话题需要唯一的 std_msgs/msg/String 发布者"})

    if require_map_topic:
        map_candidates = list(dict.fromkeys([c for c in ("/edge/perception/map", slam_ep.get("occupancy_grid")) if c]))
        active_maps = [t for t in map_candidates if topics.get(t, {}).get("publisher_count", 0) > 0]
        if not active_maps:
            issues.append({
                "severity": "error",
                "category": "missing_publisher",
                "topic": map_candidates[0],
                "detail": f"局部占据栅格话题无发布者（候选：{', '.join(map_candidates)}）",
            })
        else:
            for map_t in active_maps:
                pubs = topics.get(map_t, {}).get("publishers") or []
                if pubs and all(normalize_qos_label(p.get("durability", "")) == "VOLATILE" for p in pubs):
                    issues.append({
                        "severity": "error",
                        "category": "qos_mismatch",
                        "topic": map_t,
                        "detail": f"{map_t} 发布者均为 VOLATILE，无法满足 TRANSIENT_LOCAL 订阅契约",
                    })
        topic_checks["local_grid"] = {"candidates": map_candidates, "active": active_maps}

    # 2. Check RxO QoS mismatches across all inspected topics
    for t_name, t_meta in sorted(topics.items()):
        pubs = t_meta.get("publishers") or []
        subs = t_meta.get("subscriptions") or []
        if not pubs or not subs:
            continue
        for sub in subs:
            matched_any = False
            last_reason = "ok"
            for pub in pubs:
                ok, reason = qos_compatible(
                    pub.get("reliability", "RELIABLE"),
                    pub.get("durability", "VOLATILE"),
                    sub.get("reliability", "BEST_EFFORT"),
                    sub.get("durability", "VOLATILE"),
                )
                if ok:
                    matched_any = True
                    break
                last_reason = reason
            if not matched_any:
                issues.append({
                    "severity": "error",
                    "category": "qos_mismatch",
                    "topic": t_name,
                    "subscriber_node": sub.get("node_name", ""),
                    "detail": f"话题 {t_name} 订阅节点 {sub.get('node_name', '?')} 与现有发布者 QoS 不兼容：{last_reason}",
                })

    # 3. Check actuation chain safety
    safe_cmd = endpoints.get("safe_command", "/cmd_vel")
    safe_info = topics.get(safe_cmd, {})
    pub_cnt = safe_info.get("publisher_count", 0)
    if pub_cnt > 1:
        issues.append({
            "severity": "warning",
            "category": "multiple_cmd_vel_publishers",
            "topic": safe_cmd,
            "detail": f"底盘安全速度话题 {safe_cmd} 存在 {pub_cnt} 个并发发布者，请确认无多节点争抢控制权",
        })
    topic_checks["safe_command"] = {
        "topic": safe_cmd,
        "publisher_count": pub_cnt,
        "subscription_count": safe_info.get("subscription_count", 0),
    }

    # 4. Inspect critical ROS 2 services (if service graph was supplied / discovered)
    service_checks: dict[str, Any] = {"present": sorted(services), "missing": []}
    if services:
        expected_services = ["/edge/submit_path"]
        if slam_ep.get("map_reset_service"):
            expected_services.append(slam_ep["map_reset_service"])
        for srv in expected_services:
            if srv not in services:
                service_checks["missing"].append(srv)
                issues.append({
                    "severity": "warning",
                    "category": "missing_service",
                    "service": srv,
                    "detail": f"关键服务 {srv} 尚未在 ROS 2 图中注册就绪",
                })

    # 5. Inspect TF links & frame chain
    tf_pub_cnt = topics.get("/tf", {}).get("publisher_count", 0) + topics.get("/tf_static", {}).get("publisher_count", 0)
    tf_checks = {
        "tf_publishers": topics.get("/tf", {}).get("publisher_count", 0),
        "tf_static_publishers": topics.get("/tf_static", {}).get("publisher_count", 0),
        "observed_edges": [f"{p}->{c}" for p, c in tf_links],
    }
    if require_tf and tf_pub_cnt <= 0 and not tf_links:
        issues.append({
            "severity": "error",
            "category": "missing_tf",
            "topic": "/tf",
            "detail": "未检测到 /tf 或 /tf_static 发布者，无法确认外参坐标树连通性",
        })

    normalized_loc = None
    if isinstance(loc_status, dict):
        normalized_loc = dict(loc_status, mode=normalize_localization_mode(loc_status.get("mode")))

    semantic_topic = require_semantic_topic or "/edge/semantic/observation"
    sem_info = topics.get(semantic_topic, {})
    sem_pub_cnt = sem_info.get("publisher_count", 0)
    sem_types = set(sem_info.get("types") or [])
    semantic_provider_ready = sem_pub_cnt == 1 and (not sem_types or sem_types == {"std_msgs/msg/String"})

    gnss_candidates = ("/rtk/gngga", "/fix", "/gps/fix", "/gnss/fix", "/navsat/fix")
    active_gnss = [t for t in gnss_candidates if topics.get(t, {}).get("publisher_count", 0) > 0]
    loc_gnss_valid = None
    if isinstance(normalized_loc, dict):
        if "gnss_valid" in normalized_loc:
            loc_gnss_valid = bool(normalized_loc.get("gnss_valid"))
        elif "fix_quality" in normalized_loc and isinstance(normalized_loc.get("fix_quality"), int):
            loc_gnss_valid = normalized_loc["fix_quality"] >= 1
    gnss_ready = bool(active_gnss) and (loc_gnss_valid is not False)

    rgb_topics = [
        t for t, meta in topics.items()
        if meta.get("publisher_count", 0) > 0
        and any(k in t.lower() for k in ("color/image", "rgb/image", "/camera/image"))
    ]
    depth_topics = [
        t for t, meta in topics.items()
        if meta.get("publisher_count", 0) > 0
        and any(k in t.lower() for k in ("depth", "aligned_depth"))
        and "camera_info" not in t.lower()
    ]
    cam_info_topics = [
        t for t, meta in topics.items()
        if meta.get("publisher_count", 0) > 0 and "camera_info" in t.lower()
    ]
    camera_provenance_ready = bool(rgb_topics) and bool(depth_topics) and bool(cam_info_topics)

    aligned_flag = normalized_loc.get("aligned") if isinstance(normalized_loc, dict) and "aligned" in normalized_loc else None
    qos_error_topics = {x.get("topic") for x in issues if x.get("category") == "qos_mismatch"}
    odom_ok = bool(active_odom) and not any(t in qos_error_topics for t in active_odom)
    scan_ok = scan_info.get("publisher_count", 0) > 0 and scan_topic not in qos_error_topics
    grid_ok = (not require_map_topic) or (bool(topic_checks.get("local_grid", {}).get("active")) and not any(
        t in qos_error_topics for t in (topic_checks.get("local_grid", {}).get("active") or ())
    ))
    tf_ok = (not require_tf) or (tf_pub_cnt > 0 or bool(tf_links))

    read_missing: list[str] = []
    if not odom_ok:
        read_missing.append("fresh_odometry_pose")
    if aligned_flag is False:
        read_missing.append("odom_map_alignment")

    nav_missing: list[str] = []
    if not odom_ok:
        nav_missing.append("fresh_odometry_pose")
    if not scan_ok:
        nav_missing.append("obstacle_scan")
    if not grid_ok:
        nav_missing.append("local_occupancy_grid")
    if not tf_ok:
        nav_missing.append("tf_extrinsics")
    if aligned_flag is False:
        nav_missing.append("odom_map_alignment")

    gnss_missing: list[str] = []
    if not active_gnss:
        gnss_missing.append("gnss_topic_publisher")
    if loc_gnss_valid is False:
        gnss_missing.append("valid_gnss_fix")

    visual_missing: list[str] = []
    if not odom_ok:
        visual_missing.append("fresh_odometry_pose")
    if not rgb_topics:
        visual_missing.append("camera_rgb_image")
    if not depth_topics:
        visual_missing.append("camera_aligned_depth")
    if not cam_info_topics:
        visual_missing.append("camera_calibration_info")
    if not semantic_provider_ready:
        visual_missing.append("unique_semantic_observation_provider")

    task_readiness: dict[str, dict[str, Any]] = {
        "known_map_read_query": {
            "ready": len(read_missing) == 0,
            "required_sensors": ["odometry"],
            "optional_sensors": ["odom_map_alignment_if_map_frame"],
            "not_required_sensors": ["gnss", "live_visual_detector", "scan"],
            "missing": read_missing,
        },
        "known_map_navigation": {
            "ready": len(nav_missing) == 0,
            "required_sensors": ["odometry", "scan", "local_occupancy_grid"],
            "optional_sensors": ["odom_map_alignment_if_map_frame", "gnss_outdoor_reloc"],
            "not_required_sensors": ["gnss", "live_visual_detector"],
            "missing": nav_missing,
        },
        "gnss_wgs84_query": {
            "ready": gnss_ready,
            "required_sensors": ["gnss_rtk_fix"],
            "not_required_sensors": ["live_visual_detector"],
            "active_topics": active_gnss,
            "fallback_when_unavailable": "sourced_local_pose_with_explicit_frame" if odom_ok else "pose_unavailable",
            "missing": gnss_missing,
        },
        "live_visual_facility_discovery": {
            "ready": len(visual_missing) == 0,
            "required_sensors": [
                "odometry",
                "camera_rgb_image",
                "camera_aligned_depth",
                "camera_calibration_info",
                "unique_semantic_observation_provider",
            ],
            "not_required_sensors": ["gnss"],
            "semantic_topic": semantic_topic,
            "semantic_publisher_count": sem_pub_cnt,
            "camera_provenance_ready": camera_provenance_ready,
            "provenance_chain": [
                "image_sha256",
                "stamp_s",
                "multi_view_confirmation",
                "entity_id",
                "map_id",
                "map_revision",
            ],
            "fallback_when_unavailable": "unmapped_candidates_only",
            "missing": visual_missing,
        },
    }

    blocking = [x for x in issues if x["severity"] == "error"]
    return {
        "schema_version": 1,
        "ready": len(blocking) == 0,
        "node_count": len(nodes),
        "nodes": sorted(nodes),
        "slam_backend": slam,
        "slam_adapter": slam_adapter_summary,
        "localization_status": normalized_loc,
        "topic_checks": topic_checks,
        "task_readiness": task_readiness,
        "readiness_scope": "ros_graph",
        "service_checks": service_checks,
        "tf_checks": tf_checks,
        "issues": issues,
    }


def inspect_live_ros_graph(node, *, settle_s: float = 0.35) -> dict:
    """Introspect live ROS 2 graph nodes, topics, QoS profiles, and services via rclpy."""
    import rclpy

    deadline = time.monotonic() + max(0.05, settle_s)
    while time.monotonic() < deadline:
        rclpy.spin_once(node, timeout_sec=0.05)

    discovered_nodes = []
    for name, namespace in node.get_node_names_and_namespaces():
        prefix = "" if namespace in ("", "/") else namespace.rstrip("/")
        discovered_nodes.append(f"{prefix}/{name}")

    topics: dict[str, dict] = {}
    for topic_name, topic_types in node.get_topic_names_and_types():
        pubs_raw = node.get_publishers_info_by_topic(topic_name)
        subs_raw = node.get_subscriptions_info_by_topic(topic_name)
        pubs = [
            {
                "node_name": p.node_name,
                "reliability": normalize_qos_label(p.qos_profile.reliability),
                "durability": normalize_qos_label(p.qos_profile.durability),
            }
            for p in pubs_raw
        ]
        subs = [
            {
                "node_name": s.node_name,
                "reliability": normalize_qos_label(s.qos_profile.reliability),
                "durability": normalize_qos_label(s.qos_profile.durability),
            }
            for s in subs_raw
        ]
        topics[topic_name] = {
            "types": list(topic_types),
            "publisher_count": len(pubs),
            "subscription_count": len(subs),
            "publishers": pubs,
            "subscriptions": subs,
        }

    services: dict[str, list[str]] = {}
    if hasattr(node, "get_service_names_and_types"):
        for srv_name, srv_types in node.get_service_names_and_types():
            services[srv_name] = list(srv_types)

    return {
        "stamp_ns": time.time_ns(),
        "nodes": sorted(set(discovered_nodes)),
        "topics": topics,
        "services": services,
    }


def serve_graph_probe(
    node,
    *,
    bind: str = "127.0.0.1",
    port: int = 8137,
    manifest: dict | None = None,
    require_map_topic: bool = True,
    require_tf: bool = False,
    require_semantic_topic: str | None = None,
) -> None:
    """Serve read-only /health and /graph endpoints exposing live SLAM-agnostic ROS graph checks."""

    class GraphHandler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path not in ("/health", "/graph"):
                return self._send(404, {"error": "unknown_endpoint"})
            snap = inspect_live_ros_graph(node, settle_s=0.15)
            report = evaluate_ros_graph_readiness(
                snap,
                manifest=manifest,
                require_map_topic=require_map_topic,
                require_tf=require_tf,
                require_semantic_topic=require_semantic_topic,
            )
            if self.path == "/health":
                return self._send(
                    200 if report["ready"] else 503,
                    {
                        "status": "ok" if report["ready"] else "degraded",
                        "node_count": report["node_count"],
                        "slam_backend": report["slam_backend"],
                        "issue_count": len(report["issues"]),
                        "readiness_scope": report["readiness_scope"],
                    },
                )
            return self._send(200, report)

        def log_message(self, format, *args):
            return

    with ThreadingHTTPServer((bind, port), GraphHandler) as server:
        server.serve_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--settle-s", type=float, default=0.5)
    parser.add_argument("--no-require-map", action="store_true")
    parser.add_argument("--require-tf", action="store_true")
    parser.add_argument("--require-semantic-topic", metavar="TOPIC",
                        help="Require one std_msgs/msg/String publisher for this site's semantic observations")
    parser.add_argument("--serve", action="store_true", help="Serve read-only HTTP /health and /graph probe")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8137)
    args = parser.parse_args(argv)

    manifest = load_embodiment_manifest(args.manifest) if args.manifest.exists() else None
    import rclpy

    rclpy.init(args=[])
    node = rclpy.create_node("edge_ros_graph_inspector")
    try:
        if args.serve:
            serve_graph_probe(
                node,
                bind=args.bind,
                port=args.port,
                manifest=manifest,
                require_map_topic=not args.no_require_map,
                require_tf=args.require_tf,
                require_semantic_topic=args.require_semantic_topic,
            )
            return 0
        snap = inspect_live_ros_graph(node, settle_s=args.settle_s)
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
    report = evaluate_ros_graph_readiness(
        snap,
        manifest=manifest,
        require_map_topic=not args.no_require_map,
        require_tf=args.require_tf,
        require_semantic_topic=args.require_semantic_topic,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
