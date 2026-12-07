"""Read-only observation of the requested initial board placement on a commissioned rover."""
import math

import numpy as np

from calibration import checks
from calibration.board_clip import stationary
from edge_contracts.spatial_facts import rotation


GUIDANCE = "请将标定板竖直放在车头正前方，板底落地，四个黑码正对相机。让前雷达看全四孔，保持板和车静止。"


def placement_sample(profile, inspect, observation):
    """Classify one measured RGB and LiDAR pair. Ground contact is estimated in the surveyed base frame."""
    gate=profile["front_placement"]
    role=gate["lidar_role"]
    camera=profile["camera"]
    camera_guided = bool(gate.get("allow_camera_guided_approach") and profile.get("capture_navigation"))
    if (inspect.get("camera_frame")!=camera["frame"] or profile["solver"]["camera_frame"]!=camera["frame"]
            or not inspect.get("camera_pose_observed") or inspect.get("camera_detections")!=1
            or set(inspect.get("camera_marker_ids",[]))!={1,2,3,4} or not isinstance(observation,dict)):
        return "front_markers_required",None
    metric=inspect.get("lidar_measurements",{}).get(role,{})
    lidar=observation.get("lidars",{}).get(role) or {}
    lidar_ok = (
        metric.get("condition")=="board_observed"
        and metric.get("hole_count")==4
        and len(lidar.get("holes_m",[]))==4
    )
    if not lidar_ok and not camera_guided:
        return "front_four_holes_required",None
    plane=observation.get("camera") or {}
    xyz=np.asarray(plane.get("all_marker_corners_m"),dtype=float)
    center=np.asarray(plane.get("center_m"),dtype=float)
    normal=np.asarray(plane.get("normal"),dtype=float)
    if (xyz.shape!=(16,3) or center.shape!=(3,) or normal.shape!=(3,) or
            not all(np.isfinite(p).all() for p in (xyz,center,normal)) or not np.all(xyz[:,2]>0)
            or not math.isclose(float(np.linalg.norm(normal)),1.,abs_tol=.01)):
        return "measured_board_geometry_required",None
    try:
        checks.extrinsic(profile,"rgbd",camera)
    except checks.Invalid:
        return "surveyed_camera_mount_required",None
    mount=profile["extrinsics"]["rgbd"]
    transform=np.asarray(rotation(mount["translation_m"],mount["rotation_xyzw"]))
    r,t=transform[:,:3],transform[:,3]
    target=r@center+t
    # Corner order is clockwise from upper left. The configured mounting distance refers to this base frame.
    centers=xyz.reshape(4,4,3).mean(axis=1)
    down=centers[2:].mean(axis=0)-centers[:2].mean(axis=0)
    if np.linalg.norm(down)<.01:
        return "measured_board_geometry_required",None
    down/=np.linalg.norm(down)
    height=profile["board_asset"]["outline_m"][1]
    bottom=(r@(center+down*height/2)+t)[2]
    facing=math.degrees(math.acos(float(np.clip((r@normal)[0],-1.,1.))))
    camera_stamp=int(inspect["camera_stamp_ns"])
    lidar_stamp=int(metric.get("stamp_ns") or camera_stamp)
    sha=inspect.get("archive_sha256")
    if (not isinstance(sha,str) or len(sha)!=64 or camera_stamp<=0 or lidar_stamp<=0
            or abs(camera_stamp-lidar_stamp)>profile["max_skew_ns"]):
        return "paired_stamps_required",None
    fwd_lo, fwd_hi = gate["forward_range_m"]
    max_lat = float(gate["max_lateral_m"])
    max_face = float(gate["max_facing_deg"])
    max_bottom_err = float(gate["max_bottom_height_error_m"])
    if camera_guided:
        cg_range = gate.get("camera_guided_forward_range_m") or [min(fwd_lo, 1.25), max(fwd_hi, 4.8)]
        fwd_lo, fwd_hi = float(cg_range[0]), float(cg_range[1])
        max_lat = max(max_lat, float(gate.get("camera_guided_max_lateral_m", 1.05)))
        max_face = max(max_face, float(gate.get("camera_guided_max_facing_deg", 28.0)))
        max_bottom_err = max(max_bottom_err, 0.18)
    if (not fwd_lo<=target[0]<=fwd_hi or
            abs(target[1])>max_lat or facing>max_face or
            abs(bottom-gate["ground_z_base_m"])>max_bottom_err or
            (r@down)[2]>-math.cos(math.radians(max_face))):
        return "place_board_front_and_grounded",None
    cond = "hold_stationary" if lidar_ok else "hold_stationary_camera_guided"
    return cond,dict(camera_stamp_ns=camera_stamp,lidar_stamp_ns=lidar_stamp,
            archive_sha256=sha,camera=plane,lidar=lidar if lidar_ok else None,
            camera_guided_only=not lidar_ok,
            base_frame=profile["base_frame"],center_base_m=target.tolist(),
            estimated_bottom_z_base_m=float(bottom),facing_error_deg=facing)


def same_placement(first, second, limits):
    if (first is None or second is None or first["archive_sha256"]==second["archive_sha256"]
            or not 0<second["camera_stamp_ns"]-first["camera_stamp_ns"]<=limits["max_gap_s"]*1e9
            or not stationary(first["camera"],second["camera"],limits)):
        return False
    if first.get("lidar") is not None and second.get("lidar") is not None:
        return (0<second["lidar_stamp_ns"]-first["lidar_stamp_ns"]<=limits["max_gap_s"]*1e9
                and stationary(first["lidar"],second["lidar"],limits))
    return bool(first.get("camera_guided_only") or second.get("camera_guided_only"))
