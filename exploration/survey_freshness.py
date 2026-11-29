"""Report which required observation failed the survey runtime's freshness gates."""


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
):
    if rewind:
        return {"sensor": "clock", "reason": "clock_rewound"}
    if require_sim_clock:
        if not clock:
            return {"sensor": "clock", "reason": "missing"}
        if now - clock[1] > 1.4:
            return {"sensor": "clock", "reason": "arrival_stale", "arrival_age_s": now - clock[1], "limit_s": 1.4}
    for sensor, row, limit in (("pose", pose, 1.2), ("grid", grid, 3.0), ("scan", scan, 1.2)):
        if not row:
            return {"sensor": sensor, "reason": "missing"}
        arrival_age = now - row[1]
        if arrival_age > limit:
            return {"sensor": sensor, "reason": "arrival_stale", "arrival_age_s": arrival_age, "limit_s": limit}
        if require_sim_clock:
            stamp_age = clock[0] - row[0]
            if not -250_000_000 <= stamp_age <= limit * 1e9:
                return {
                    "sensor": sensor,
                    "reason": "capture_time_outside_window",
                    "capture_age_s": stamp_age / 1e9,
                    "min_age_s": -0.25,
                    "max_age_s": limit,
                }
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
    for sensor, row in (("pose", pose), ("grid", grid)):
        if row[2]["frame"] != expected_frame:
            return {
                "sensor": sensor,
                "reason": "frame_mismatch",
                "frame": row[2]["frame"],
                "expected_frame": expected_frame,
            }
    return None
