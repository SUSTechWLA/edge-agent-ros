"""SDD-137. Export a bounded, presentation-only subset of the reviewed SDD-136 observations.

Run locally with --edge <150/edge> --learn <147/edge> --control <148/edge>.
Add --check to verify the checked-in asset. The site build needs no private input.
"""

import argparse
import base64
from collections import Counter
import csv
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import struct


DEST = Path(__file__).resolve().parents[2] / "site/harness-data.js"
VOXEL_CM = 12
PACK = struct.Struct("<HhhhBBB")
MODES = {"RTK_ALIGNING_YAW", "RTK_FIXED", "GNSS_HOLD_PENDING", "INDOOR_ODOM_HOLD", "GNSS_REACQUIRING"}
# Pin the reviewed inputs, not arbitrary logs. A new experiment needs a separate data review.
SOURCES = {
    147: {"intent/result.json": "bb24e68e56958f26acd4c4f0f0181ececc6dae633d55f3d7f92d1eb7dd04dff3"},
    148: {"intent/result.json": "1a74dcadcf1254500ee045d015244b7f16acf7ef87165eb7d21712d88246e744"},
    150: {
        "intent/result.json": "4ae229de1c122c9c0ade052fc12f6fc8a5ec23673eb63cbdbba409932c922b91",
        "tools.jsonl": "7a30df26803b352f07b351435a8ec6f277e60d10be13a03cf8da210cea988947",
        "fusion/trajectory.csv": "452a38dff2d998d2cea37ea1af048cace10ceb99955815bc32d21da917d49f44",
        "fusion/scan.jsonl": "b68586dfee256d769ea3b7b14a4ea332b425731802c74d26e0876b31b8ed79bc",
        "rgb/cockpit.jsonl": "f24b9f1fbff120a471a348479150fe3d304860122bf5f830732ba114771d5c3d",
        "rgb/pixel-check.json": "2ec9517fbb639b714934b15639321d9538801fff22bed254d54e22411e71ffb2",
    },
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def data(root, run, key):
    folder = root.resolve(strict=True)
    source = folder / key
    require(folder.name == "edge" and source.resolve(strict=True) == source, "expected an edge archive")
    block = source.read_bytes()
    require(sha256(block).hexdigest() == SOURCES[run][key], "unexpected or incomplete run")
    return block


def lines(edge, name):
    for line in io.BytesIO(data(edge, 150, name)):
        yield json.loads(line)


def summary(run, result):
    require(result["verified_run"] and result["state"] == "SUCCEEDED", "unverified completion")
    children = result["children"]
    require(len(children) == 6 and all(c["state"] == "SUCCEEDED" for c in children), "missing observation")
    return dict(run=run, learning=result["learning_enabled"], stations=len(children),
                plannerCalls=sum(c["planner_requests"] for c in children),
                skillHits=sum(reused(result, c) for c in children), steps=len(result["steps"]),
                seconds=round((result["terminal_ns"]-result["submitted_ns"])/1e9, 3))


def reused(result, child):
    receipt = (result.get("learning") or {}).get("receipt", {})
    return bool(receipt.get("state") == "published" and receipt.get("digest")
                and receipt["digest"] == child.get("reused_digest") and child["planner_requests"] == 0
                and child["provider"].startswith("skill/"+receipt["skill_id"]+"@"))


class Origin:
    """Use the first accepted local vehicle pose as both axes and time origin."""
    def __init__(self, row):
        self.ns = int(row["stamp_ns"])
        self.x, self.y, self.yaw = (float(row[k]) for k in ("x", "y", "yaw"))
        self.c, self.s = math.cos(self.yaw), math.sin(self.yaw)

    def time(self, ns):
        delta = int(ns) - self.ns
        require(0 <= delta < 600_000_000_000, "time outside presentation")
        return round(delta/1e9, 3)

    def pose(self, row):
        x, y = float(row["x"])-self.x, float(row["y"])-self.y
        angle = math.remainder(float(row["yaw"])-self.yaw, math.tau)
        require(math.hypot(x, y) < 40, "position outside local extent")
        return self.c*x+self.s*y, self.c*y-self.s*x, angle

    def display(self, row):
        x, y, yaw = self.pose(row)
        return dict(x=round(x, 3), y=round(y, 3), yaw=round(yaw, 5))


def trajectory(origin, poses):
    trail = []
    for i, pose in enumerate(poses):
        mode = pose["mode"]
        require(mode in MODES, "unexpected localization state")
        if i % 2 == 0 or i == len(poses)-1 or mode != poses[i-1]["mode"]:
            p = origin.display(pose)
            trail.append([origin.time(pose["stamp_ns"]), p["x"], p["y"], p["yaw"], mode, int(pose["updates"])])
    require(all(0 < b[0]-a[0] < .21 and a[5] <= b[5] for a, b in zip(trail, trail[1:])),
            "missing, duplicate or out-of-order odometry")
    return trail


def movement(edge, origin):
    events = list(lines(edge, "tools.jsonl"))
    start = [event for event in events if event["kind"] == "dispatch"]
    end = {event["op"]: event["time_ns"] for event in events
           if event["kind"] == "terminal" and event["state"] == "SUCCEEDED"}
    require(len(start) == 7 and start[-1]["tool"] == "return_start", "unexpected motion count")
    wanted = {e["pose"]["scan_ns"] for e in start[:-1]}
    sweeps = {s["stamp_ns"]: s["ranges"] for s in lines(edge, "fusion/scan.jsonl") if s["stamp_ns"] in wanted}
    moves = []
    for event in start[:-1]:
        angles, depths = zip(*event["candidates"])
        require(angles == tuple(range(-90, 91, 10)) and event["tool"] == "explore", "unexpected candidates")
        scan = sweeps[event["pose"]["scan_ns"]]
        require(len(scan) == 360 and all(0 < v <= 20 for v in scan), "missing or invalid return")
        meters = event["args"]["meters"]
        chosen = max((min(d, meters+2)-.012*abs(a), -abs(a), a) for a, d in zip(angles, depths) if d >= meters)
        require(chosen[-1] == event["selected_deg"], "unverified direction")
        moves.append(dict(t=origin.time(event["time_ns"]), end=origin.time(end[event["op"]]),
                          op=int(event["op"].split("/")[-1]), **origin.display(event["pose"]),
                          meters=meters, chosen=chosen[-1], depths=[round(d, 5) for d in depths], ranges=scan))
    return moves, origin.time(start[-1]["time_ns"])


def stations(origin, result):
    observations = []
    for child in result["children"]:
        sample = child["evidence"]
        x, y, _ = origin.pose(sample["pose"])
        observations.append(dict(t=origin.time(child["end_ns"]), x=round(x, 3), y=round(y, 3),
                                 clearance=round(sample["clearance"]["clearance_m"], 4), skill=reused(result, child)))
    return observations


def visible_cloud(edge, origin):
    """Group both verified RGB layers into local voxels, never exporting source images or samples."""
    check = json.loads(data(edge, 150, "rgb/pixel-check.json"))
    require(check["sha256"] == SOURCES[150]["rgb/cockpit.jsonl"] and all(check[k] == 0 for k in
            ("pixel_mismatch", "preview_mismatch", "depth_mismatch", "duplicate_pixel")), "invalid color report")
    counts = Counter()
    voxels = {}
    previous = -1
    for row in lines(edge, "rgb/cockpit.jsonl"):
        # Ceiling prevents revealing any observation before that sample was taken.
        tick = (int(row["stamp_ns"])-origin.ns+99_999_999)//100_000_000
        require(tick > previous and row["stats"]["paired"], "unpaired or unordered frame")
        previous = tick
        counts["frames"] += 1
        bx, by, yaw = origin.pose(row["robot"])
        c, s = math.cos(yaw), math.sin(yaw)
        for field, kind in (("colored_lidar_cloud", "lidar_rgb"), ("rgbd_cloud", "rgbd_points")):
            cloud = row["cockpit"][field]
            xyz = base64.b64decode(cloud["xyz_mm_b64"], validate=True)
            rgb = base64.b64decode(cloud["rgb8_b64"], validate=True)
            n = cloud["count"]
            require(cloud["stamp_ns"] == row["stamp_ns"] and len(xyz) == n*6 and len(rgb) == n*3,
                    "inconsistent RGB layer")
            counts[kind] += n
            for (x, y, z), (r, g, b) in zip(struct.iter_unpack("<hhh", xyz), struct.iter_unpack("BBB", rgb)):
                key = (math.floor((bx*1000+c*x-s*y)/(10*VOXEL_CM)),
                       math.floor((by*1000+s*x+c*y)/(10*VOXEL_CM)), z//(10*VOXEL_CM))
                # Average only within the first visible frame. Later observations cannot rewrite history.
                entry = voxels.setdefault(key, [tick, 0, 0, 0, 0])
                if entry[0] == tick:
                    entry[1] += r
                    entry[2] += g
                    entry[3] += b
                    entry[4] += 1
    require(all(counts[k] == check[k] for k in counts), "source count mismatch")
    packed = bytearray()
    # Insertion order preserves first-sighting time. Only cell centres and 5-bit channel bins leave the export.
    for key, (tick, r, g, b, n) in voxels.items():
        xyz_cm = [axis*VOXEL_CM+VOXEL_CM//2 for axis in key]
        color = [channel//(8*n)*8+4 for channel in (r, g, b)]
        packed.extend(PACK.pack(tick, *xyz_cm, *color))
    return base64.b64encode(packed).decode("ascii"), dict(count=len(voxels), exposure=1, voxelCm=VOXEL_CM,
        frames=counts["frames"], lidarRgb=counts["lidar_rgb"], rgbd=counts["rgbd_points"])


def export(edge, learn, control):
    result = json.loads(data(edge, 150, "intent/result.json"))
    require(summary(150, result)["skillHits"] == 5, "unexpected number of skill hits")
    comparison = [summary(run, json.loads(data(path, run, "intent/result.json")))
                  for path, run in ((learn, 147), (control, 148))]
    poses = list(csv.DictReader(io.StringIO(data(edge, 150, "fusion/trajectory.csv").decode("utf8"))))
    origin = Origin(poses[0])
    trail = trajectory(origin, poses)
    moves, return_at = movement(edge, origin)
    readings = stations(origin, result)
    before, after = [p for p in result["processes"] if p["role"] == "mission"]
    restart = [origin.time(before["stopped_ns"]), origin.time(after["ready_ns"])]
    model = result["plans"][0]["model"]
    require(model["adopted"] and model["requests"] == 1, "model receipt mismatch")
    times = [origin.time(model[key]) for key in ("start_ns", "end_ns")]
    require(times[0] < times[1] < moves[0]["t"] and readings[0]["t"] < restart[0] < restart[1] < moves[1]["t"],
            "invalid task timeline")
    for i, move in enumerate(moves):
        following = moves[i+1]["t"] if i < 5 else return_at
        require(move["t"] < move["end"] <= readings[i]["t"] < following, "invalid motion interval")
    cloud, stats = visible_cloud(edge, origin)
    stats.update(rawPoses=len(poses), modelCalls=model["requests"], updates=trail[-1][-1])
    return dict(v=1, duration=trail[-1][0], trail=trail, cloud=cloud, moves=moves, stations=readings,
                restart=restart, returnAt=return_at, model=times, summary=stats, comparison=comparison)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("edge", "learn", "control"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = export(args.edge, args.learn, args.control)
    encoded = json.dumps(result, separators=(",", ":"), allow_nan=False)
    asset = ("window.HARNESS_RUN="+encoded+";\n").encode("ascii")
    require(len(asset) < 2_000_000, "asset too large")
    if args.check:
        require(DEST.read_bytes() == asset, "unexpected published asset")
    else:
        require(not DEST.is_symlink(), "expected a plain output file")
        DEST.write_bytes(asset)
    print(json.dumps(dict(size=len(asset), sha256=sha256(asset).hexdigest(), **result["summary"])))


if __name__ == "__main__":
    main()
