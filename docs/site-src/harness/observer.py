"""SDD-137 AC-5/6, independent post-run observer.

Run observer.py --run <150 archive> [--check] after export.py. No simulator
or robot is needed. The edge export never imports this file or its data.
"""

import argparse
import base64
import csv
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import struct

from export import DEST as EDGE_ASSET, SOURCES, Origin, data, lines, require, trajectory


DEST = EDGE_ASSET.with_name("harness-observer.js")
SIM_SHA = {
    "world.csv": "886217c8a45e0e3a557581dfe626aa98524ceff77b650662430410b38377b9b7",
    "camera_qpos.jsonl": "00c8c22cbffe13792e22ec5cdf16ef7563406a55f28ae64bd678c887c1ed2013",
}
EDGE_SHA = "00ac1a9390f02f81dc83a7a457e24d3e2a4d86ee7bb287ba4a53b36eb5ef3b98"
WORLD_NS = 20_000_000
# Twenty consecutive azimuth slices at 200 Hz. The archived ROS stamp
# identifies the FIRST slice, not the instant the whole scan is available.
SWEEP_NS = 19 * 5_000_000
BEAMS = struct.Struct("<90H")


def sim_file(root, name):
    path = root / "sim" / name
    require(path.resolve(strict=True) == path, "expected a regular archive")
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == SIM_SHA[name], "unexpected or incomplete simulator record")
    return io.BytesIO(raw)


def timeline(edge):
    public = EDGE_ASSET.read_bytes()
    require(sha256(public).hexdigest() == EDGE_SHA, "edge presentation changed")
    record = json.loads(public[len(b"window.HARNESS_RUN="):-2])
    raw = data(edge, 150, "fusion/trajectory.csv")
    poses = list(csv.DictReader(io.StringIO(raw.decode("utf8"))))
    origin = Origin(poses[0])
    trail = trajectory(origin, poses)
    require(trail == record["trail"], "inconsistent edge timeline")
    return origin.ns, trail


def joints(root, t0, duration):
    # In the reviewed model qpos[0:3] is the mobile base. The following
    # six joints are Rotation, Pitch, Elbow, Wrist_Pitch, Wrist_Roll, Jaw,
    # repeated with suffix _2, then head pan and tilt. Omit all scene DOFs.
    frames = []
    previous = None
    for raw in sim_file(root, "camera_qpos.jsonl"):
        sample = json.loads(raw)
        ns = sample["stamp_ns"]
        t = round((ns-t0)/1e9, 3)
        if t > duration:
            break
        require(previous is None or ns-previous == 1_000_000_000, "incomplete articulation track")
        previous = ns
        angles = sample["qpos"][3:17]
        require(len(angles) == 14 and all(abs(a) < math.pi for a in angles), "invalid articulation")
        if t < 0:
            frames.clear()
        frames.append([t, *(round(a, 6) or 0 for a in angles)])
    require(frames[0][0] <= 0 < frames[1][0] and duration-frames[-1][0] < 1, "missing joint sample")
    return frames


def sweep(ranges):
    # These are measured horizontal ranges about the LiDAR origin, starting
    # at -180 degrees. Do not compensate, fill gaps or use world geometry.
    if ranges is None:
        return bytes(BEAMS.size)
    require(len(ranges) == 360, "invalid sweep size")
    return BEAMS.pack(*(round(r*100) if r is not None and 0 < r <= 20 else 0 for r in ranges[::4]))


def export(root):
    root = root.resolve(strict=True)
    edge = root / "edge"
    t0, trail = timeline(edge)
    rows = list(csv.DictReader(io.TextIOWrapper(sim_file(root, "world.csv"), encoding="utf8")))
    start = int(rows[0]["stamp_ns"])
    require(all(int(row["stamp_ns"]) == start+i*WORLD_NS for i, row in enumerate(rows)),
            "missing simulator tick")
    # LIO's conversion through floating seconds changes stamps by < 1 us.
    # Match the same clock tick, then use only integer offsets thereafter.
    index = round((t0-start)/WORLD_NS)
    aligned = start + index*WORLD_NS
    require(0 <= index < len(rows) and abs(aligned-t0) < 1000, "misaligned first pose")
    first = rows[index]
    origin = Origin(first)
    require(max(abs(origin.x), abs(origin.y), abs(origin.yaw), abs(float(first["distance_m"]))) < 1e-6,
            "unexpected initial axes or nonstationary start")
    scans = {}
    for sample in lines(edge, "fusion/scan.jsonl"):
        completed = sample["stamp_ns"] + SWEEP_NS
        require(completed not in scans, "duplicate scan")
        scans[completed] = sample["ranges"]
    world, packed = [], bytearray()
    for t, x, y, yaw, *_ in trail:
        offset = round(t*1e9)
        ns = aligned+offset
        require(offset % WORLD_NS == 0 and index+offset//WORLD_NS < len(rows), "unmatched pose")
        row = rows[index+offset//WORLD_NS]
        u, v, angle = origin.pose(row)
        require(math.hypot(u-x, v-y) < .025 and abs(math.remainder(angle-yaw, math.tau)) < .002,
                "inconsistent axes or localization")
        dist = float(row["distance_m"])-float(first["distance_m"])
        world.append([t, round(u, 4) or 0, round(v, 4) or 0, round(angle, 5) or 0,
                      round(float(row["v"]), 4) or 0, round(float(row["w"]), 5) or 0,
                      round(dist, 4), int(row["contacts"])])
        # Every reviewed display tick is also a sweep completion. Never
        # substitute a later observation, or silently fill a missing sweep.
        packed.extend(sweep(scans.get(ns)))
    sources = dict(world=SIM_SHA["world.csv"], joints=SIM_SHA["camera_qpos.jsonl"],
                   scans=SOURCES[150]["fusion/scan.jsonl"], run=EDGE_SHA)
    return dict(v=1, world=world, scans=base64.b64encode(packed).decode("ascii"),
                joints=joints(root, aligned, trail[-1][0]), sha256=sources)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    record = export(args.run)
    encoded = json.dumps(record, separators=(",", ":"), allow_nan=False)
    asset = ("window.HARNESS_OBSERVER="+encoded+";\n").encode("ascii")
    require(len(asset) < 500_000, "observer asset too large")
    if args.check:
        require(DEST.read_bytes() == asset, "unexpected observer asset")
    else:
        require(not DEST.is_symlink(), "expected a regular output file")
        DEST.write_bytes(asset)
    print(json.dumps(dict(size=len(asset), sha256=sha256(asset).hexdigest(), frames=len(record["world"]),
                          joints=len(record["joints"]))))


if __name__ == "__main__":
    main()
