"""Report which required observation failed the survey runtime's freshness gates."""
import math


VERSION = "1.1.0"
_LIMITS = {"pose": 1.2, "grid": 3.0, "scan": 1.2}


def clock_bound(value):
    """A site must attest the bound, including sender synchronization error."""
    if type(value) is not str or not value.isascii() or not value.isdecimal() or len(value) > 9:
        return None
    return int(value)


def capture_issue(sensor, stamp, reference, error_ns, *, simulation=False):
    if type(reference) is not int or reference <= 0:
        return {"sensor": "clock", "reason": "clock_unavailable"}
    if type(error_ns) is not int or not 0 <= error_ns < 10**9:
        return {"sensor": "clock", "reason": "clock_uncertainty_unknown"}
    if type(stamp) is not int or stamp <= 0:
        return {"sensor": sensor, "reason": "capture_time_missing"}
    age = reference - stamp
    minimum = -250_000_000 if simulation else 0
    if age - error_ns < minimum or age + error_ns > int(_LIMITS[sensor] * 1e9):
        return {"sensor": sensor, "reason": "capture_time_outside_window",
                "capture_age_s": age / 1e9, "uncertainty_ns": error_ns,
                "min_age_s": minimum / 1e9, "max_age_s": _LIMITS[sensor]}
    return None


def observation_issue(
    now,
    rewind,
    clock,
    pose,
    grid,
    scan,
    *,
    require_sim_clock=True,
    expected_frame="odom",
    ros_now_ns=None,
    uncertainty_ns=None,
):
    if rewind:
        return {"sensor": "clock", "reason": "clock_rewound"}
    if require_sim_clock:
        if not clock:
            return {"sensor": "clock", "reason": "missing"}
        if not 0 <= now - clock[1] <= 1.4:
            return {"sensor": "clock", "reason": "arrival_stale", "arrival_age_s": now - clock[1], "limit_s": 1.4}
        ros_now_ns, uncertainty_ns = clock[0], 0
    for sensor, row in (("pose", pose), ("grid", grid), ("scan", scan)):
        limit = _LIMITS[sensor]
        if not row:
            return {"sensor": sensor, "reason": "missing"}
        arrival_age = now - row[1]
        if not math.isfinite(arrival_age) or arrival_age < 0:
            return {"sensor": sensor, "reason": "arrival_clock_invalid"}
        if arrival_age > limit:
            return {"sensor": sensor, "reason": "arrival_stale", "arrival_age_s": arrival_age, "limit_s": limit}
        if type(row[0]) is not int or row[0] <= 0:
            return {"sensor": sensor, "reason": "capture_time_missing"}
    if not require_sim_clock:
        pose_stamp = pose[0]
        for sensor, row, skew_limit_s in (("scan", scan, 1.5), ("grid", grid, 3.5)):
            skew_ns = abs(pose_stamp - row[0])
            if pose_stamp > 0 and row[0] > 0 and skew_ns > skew_limit_s * 1e9:
                return {
                    "sensor": sensor,
                    "reason": "inter_sensor_stamp_skew",
                    "skew_s": skew_ns / 1e9,
                    "limit_s": skew_limit_s,
                }
    for sensor, row in (("pose", pose), ("grid", grid), ("scan", scan)):
        issue = capture_issue(sensor, row[0], ros_now_ns, uncertainty_ns, simulation=require_sim_clock)
        if issue:
            return issue
    for sensor, row in (("pose", pose), ("grid", grid)):
        if row[2]["frame"] != expected_frame:
            return {
                "sensor": sensor,
                "reason": "frame_mismatch",
                "frame": row[2]["frame"],
                "expected_frame": expected_frame,
            }
    return None
