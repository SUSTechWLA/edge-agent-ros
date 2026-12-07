"""Read-only synthetic counterexamples for SDD-075; no ROS or hardware access."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from edge_contracts.gnss_relocalization import EpochContinuousOdomFuser, GnssSlamFusionEngine
from edge_contracts.gnss_enu import SE2Transform, enu_to_lla, format_gngga, parse_rtk_gngga_json


def alternating_outliers():
    origin = (31.28, 121.5, 5.0)
    engine = GnssSlamFusionEngine(origin, lever_arm_xy=(0.0, 0.0), initial_transform=SE2Transform())
    rows = []
    for index, east in enumerate([4.8, -4.8] * 5, start=1):
        lat, lon, alt = enu_to_lla(east, 0.0, 0.0, origin)
        obs = parse_rtk_gngga_json(format_gngga(lat, lon, alt, fix_quality=4, satellites=20, hdop=0.7))
        engine.step_odometry(0.0, 0.0, 0.0)
        engine.observe_rtk(obs, odom_x=0.0, odom_y=0.0, odom_yaw=0.0)
        rows.append(dict(n=index, input_east_m=east, transform=engine.t_map_odom.to_list(),
                         mode=engine.mode, accepted=engine.updates_applied,
                         rejected=engine.outliers_rejected, reported_std_m=engine.pos_std_m))
    return {"stationary_true_pose": [0, 0, 0], "samples": rows,
            "bug_reproduced": engine.updates_applied > 0}


def unequal_rate_dropout():
    fuser = EpochContinuousOdomFuser()
    speed = 0.2
    rows = []
    max_gap_error = 0.0
    for tick in range(151):
        t = tick / 50.0
        true_x = speed * t
        fuser.ingest_wheel_imu(true_x, 0.0, 0.0, mono_s=t)
        livo_delivered = tick % 5 == 0 and (tick <= 10 or tick >= 60)
        if livo_delivered:
            fuser.ingest_livo(true_x, 0.0, 0.0, mono_s=t)
        if 0.2 < t < 1.2:
            max_gap_error = max(max_gap_error, abs(fuser.pose["x"] - true_x))
        if tick in (0, 10, 35, 38, 59, 60, 65, 70, 100, 150):
            rows.append(dict(t=t, true_x=true_x, output_x=fuser.pose["x"],
                             error_m=fuser.pose["x"] - true_x,
                             source=fuser.active_source, livo_delivered=livo_delivered))
    return {"wheel_hz": 50, "livo_hz": 10, "speed_m_s": speed,
            "livo_no_delivery_interval_s": [0.2, 1.2], "samples": rows,
            "max_error_during_gap_m": max_gap_error,
            "final_error_m": fuser.pose["x"] - 0.6,
            "bug_reproduced": abs(fuser.pose["x"] - 0.6) > 0.01}


if __name__ == "__main__":
    print(json.dumps({
        "scope": "Synthetic deterministic inputs; no hardware. Current default SDD-075 engine, no tracking-manifest WIP path.",
        "source_sha256": {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in (
            "edge_contracts/gnss_relocalization.py", "edge_contracts/gnss_enu.py")},
        "alternating_outliers": alternating_outliers(),
        "unequal_rate_dropout": unequal_rate_dropout(),
    }, indent=2))
