"""Source-bound spatial facts for active observations. Angles use ROS body axes."""
import math
import re


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def vector(value, length):
    return isinstance(value, list) and len(value) == length and all(map(number, value))


def pose_at(stamp, row):
    if (not isinstance(row, dict) or row.get("frame") != "boot_odom"
            or not re.fullmatch(r"[a-f0-9]{32}:[1-9][0-9]*", str(row.get("epoch")))
            or type(row.get("stamp_ns")) is not int or abs(stamp-row["stamp_ns"]) > 250_000_000
            or not vector(row.get("position_m"), 3) or not vector(row.get("orientation_xyzw"), 4)
            or abs(math.hypot(*row["orientation_xyzw"])-1) > .001
            or not number(row.get("yaw_rad")) or abs(row["yaw_rad"]) > math.pi):
        raise ValueError("missing_time_matched_boot_pose")
    return {key:row[key] for key in ("frame","epoch","stamp_ns","position_m","orientation_xyzw","yaw_rad")}


def scan_at(stamp, row):
    """Keep the local sweep bounded. Null means a valid no-return beam; unobserved_bins marks blind beams."""
    if (not isinstance(row, dict) or type(row.get("stamp_ns")) is not int
            or abs(stamp-row["stamp_ns"]) > 300_000_000 or row.get("frame") != "fixture_clearance"
            or not number(row.get("range_m")) or not 0 < row["range_m"] <= 30
            or not number(row.get("angle_min")) or not number(row.get("angle_step"))):
        raise ValueError("missing_time_matched_perimeter")
    ranges = row.get("ranges_m")
    step = row["angle_step"]
    if (not isinstance(ranges,list) or not 180 <= len(ranges) <= 1440
            or not 0 < step < .04 or abs(step*len(ranges)-math.tau) > .05
            or not all(r is None or number(r) and 0 < r <= row["range_m"] for r in ranges)):
        raise ValueError("unknown_or_incomplete_perimeter")
    unobserved = row.get("unobserved_bins", [])
    if (not isinstance(unobserved, list)
            or any(type(i) is not int or not 0 <= i < len(ranges) for i in unobserved)
            or len(set(unobserved)) >= len(ranges)):
        raise ValueError("unknown_or_incomplete_perimeter")
    return row


def _wrap_angle(rad):
    return math.atan2(math.sin(rad), math.cos(rad))


def direction_observed(scan, xy, *, swept_radius_m=0.41):
    """Verify the requested travel direction has fresh, observed perimeter rays (never blind/NaN)."""
    unobserved = set(scan.get("unobserved_bins") or ())
    observed_map = scan.get("observed_sectors")
    x, y = xy
    dist = math.hypot(x, y)
    if dist < 1e-6:
        return len(unobserved) == 0
    if isinstance(observed_map, dict):
        if x > 0.02 and observed_map.get("front") is False:
            return False
        if x < -0.02 and observed_map.get("rear") is False:
            return False
        if y > 0.08 and observed_map.get("left") is False:
            return False
        if y < -0.08 and observed_map.get("right") is False:
            return False
    if not unobserved:
        return True
    heading = math.atan2(y, x)
    half_cone = min(math.pi / 2, max(0.38, math.atan2(swept_radius_m, max(0.15, dist))))
    step = scan["angle_step"]
    angle_min = scan["angle_min"]
    for idx in unobserved:
        ang = angle_min + idx * step
        if abs(_wrap_angle(ang - heading)) <= half_cone:
            return False
        if x > 0.02 and math.cos(ang) >= 0.25:
            return False
        if x < -0.02 and math.cos(ang) <= -0.25:
            return False
    return True


def clearance(scan, xy):
    """Distance from observed returns to the swept centre line, in metres. Blind directions yield 0.0 m."""
    if not direction_observed(scan, xy):
        return 0.
    x, y = xy
    length2 = x*x + y*y
    nearest = max(0., scan["range_m"]-math.sqrt(length2))
    unobserved = set(scan.get("unobserved_bins") or ())
    for i, r in enumerate(scan["ranges_m"]):
        if r is None or i in unobserved:
            continue
        angle = scan["angle_min"] + i*scan["angle_step"]
        ox,oy = r*math.cos(angle),r*math.sin(angle)
        t = min(1., max(0., (ox*x+oy*y)/length2)) if length2 else 0.
        # Allow a beam interval for uncertainty at each observed return.
        nearest = min(nearest, math.hypot(ox-t*x,oy-t*y)-r*scan["angle_step"])
    return max(0., nearest)


def sectors(scan):
    names = ("front", "left", "rear", "right")
    result = {name: scan["range_m"] for name in names}
    total_counts = {name: 0 for name in names}
    unobs_counts = {name: 0 for name in names}
    unobserved = set(scan.get("unobserved_bins") or ())
    for i, r in enumerate(scan["ranges_m"]):
        idx = round((scan["angle_min"] + i*scan["angle_step"])/(math.pi/2)) % 4
        name = names[idx]
        total_counts[name] += 1
        if i in unobserved:
            unobs_counts[name] += 1
            continue
        if r is not None:
            result[name] = min(result[name], r)
    observed_override = scan.get("observed_sectors") if isinstance(scan.get("observed_sectors"), dict) else {}
    out = {}
    for name in names:
        blind = (observed_override.get(name) is False
                 or (total_counts[name] > 0 and unobs_counts[name] * 4 >= total_counts[name]))
        out[name] = None if blind else round(result[name], 2)
    return out


def world_position(pose, local):
    x,y,z = local
    c,s = math.cos(pose["yaw_rad"]),math.sin(pose["yaw_rad"])
    bx,by,bz = pose["position_m"]
    return [bx+c*x-s*y, by+s*x+c*y, bz+z]


def compact_context(row):
    """Project only bounded, typed facts to the model, without any raw scan."""
    if not isinstance(row,dict) or type(row.get("stamp_ns")) is not int or row["stamp_ns"] <= 0:
        raise ValueError("missing_capture_navigation")
    pose = pose_at(row["stamp_ns"], row.get("robot"))
    target = row.get("target")
    area = row.get("nearest_observed_m")
    if (not isinstance(target,dict) or not vector(target.get("position_m"),3)
            or target.get("bearing") not in ("front","front_left","front_right","rear")
            or not number(target.get("range_m")) or target["range_m"] < 0
            or not isinstance(area,dict) or set(area) != {"front","left","rear","right"}
            or not all(v is None or (number(v) and 0 < v <= 30) for v in area.values())
            or all(v is None for v in area.values())):
        raise ValueError("invalid_capture_navigation")
    return dict(frame=pose["frame"], origin_epoch=pose["epoch"], stamp_ns=str(row["stamp_ns"]),
                robot_xyz_m=[round(v,3) for v in pose["position_m"]],
                robot_orientation_xyzw=[round(v,5) for v in pose["orientation_xyzw"]],
                robot_heading_deg=round(math.degrees(pose["yaw_rad"]),1),
                target_xyz_m=[round(v,3) for v in target["position_m"]], target_bearing=target["bearing"],
                target_range_m=round(target["range_m"],2), nearest_observed_m=area)
