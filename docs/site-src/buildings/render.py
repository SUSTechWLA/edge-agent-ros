"""SDD-157. Offline XLeRobot tracking camera for three recorded, known-floor missions.

Run from the repository using the project Python wrapper. The private asset root
contains SDD133-*/sdd130-mjcf/final and SDD142-*/field-strict. Supply --lib paths
for MuJoCo 3.17, NumPy and OpenCV and pass --ffmpeg and --ffprobe for export.
--preview writes contact sheets only. No network connection, planner or driver.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "docs/site/buildings"
WORK = ROOT / ".ci-results/replay"
FPS = 20
WIDTH, HEIGHT = 1152, 648
MAP = "d5bfbb7e74ec945841867551bffb632027402642ba1de0dc129d062b4a2687cf"
MJCF = "97345c413eeb561da3077a1c70f166e355e6d79953487b9549b530fc9f9b71eb"
FIELD = "9f096621107973644660f8b19cb7f0331a59800bfab8f325fcc56a72d27611c5"
TRIALS = {"atrium": ("E2", 197), "detour": ("Hall", 409), "recharge": ("W2", 301)}
# Wall-clock holds for reading existing events. They are not sensor timestamps.
HOLDS = {"atrium": {2:40, 6:40, 10:40}, "detour": {}, "recharge": {54:60, 81:20}}
# Camera azimuth relative to the inward door normal. A raised viewpoint keeps
# the actual vehicle in view alongside walls. These angles are not odometry.
CAMERA = {
    "atrium": [(0,12), (30,5), (65,4), (81,57), (110,55), (121,0), (136,-58), (172,-58), (196,-4)],
    "detour": [(0,12), (30,4), (44,-42), (76,-47), (90,-20), (111,-40),
               (126,0), (150,0), (166,62), (225,62), (241,26), (259,20), (282,32),
               (300,-30), (318,-30), (336,-35), (349,0), (365,6), (375,10), (396,-25), (409,-18)],
    "recharge": [(0,12), (27,4), (54,8), (81,2), (152,0), (166,50),
                 (202,50), (214,0), (230,-50), (253,-65), (276,-84), (301,-80)],
}


# The omnidirectional base can translate without turning, e.g. on the return to the dock.
FACING = {
    "atrium": [(0,0),(63,0),(84,87),(107,86),(117,0),(136,-86),(183,-86),(197,0)],
    "detour": [(0,0),(36,0),(48,-83),(100,-84),(121,0),(149,0),(170,87),(227,88),
               (245,0),(251,0),(271,73),(289,0),(307,-82),(344,-76),(368,0),(386,-65),(409,0)],
    "recharge": [(0,0),(152,0),(170,84),(200,86),(211,0),(229,-87),(285,-88),(301,0)],
}


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(path, digest, *, lf=False):
    raw = path.read_bytes()
    if lf:
        raw = raw.replace(b"\r\n", b"\n")
    check(hashlib.sha256(raw).hexdigest() == digest, path.name)
    return raw


def unpack(trial):
    points = [trial["targets"]["充电桩"]]
    stages = []
    for leg in trial["legs"]:
        start = len(points)-1
        check(leg["points"][0] == points[-1], "disconnected trace")
        for x, y in leg["points"][1:]:
            u, v = points[-1]
            n = abs(x-u) + abs(y-v)
            check(n and (x == u or y == v), "non-cardinal motion")
            points.extend([[u+(x-u)*i//n, v+(y-v)*i//n] for i in range(1,n+1)])
        stop = len(points)-1
        check((stop-start)/10 == leg["metres"], "segment distance")
        if leg["kind"] == "navigate":
            check(points[-1] == trial["targets"][leg["place"]], "wrong station")
            stages.append(stop)
    return points, stages


def world(trial, meta, height):
    points, stops = unpack(trial)
    door, = [d for d in meta["doors"] if d["key"] == trial["building"]]
    dx, dy = door["outward"]
    w = meta["w"]
    check(w == 3841 and meta["step"] == .1, "unexpected grid")
    coords = []
    for x, y in points:
        index = door["inside"] + (x-80)*(dy-dx*w) - (y-25)*(dx+dy*w)
        if not coords:
            check(index == door["outside"], "wrong exterior")
        z = .001*struct.unpack_from("<h", height, index*2)[0]
        coords.append([-236+.1*(index%w), -210+.1*(index//w), z])
    return np.array(coords), stops, math.degrees(math.atan2(-dy,-dx))


def ease(keys, t):
    for (x,a),(y,b) in zip(keys,keys[1:]):
        if t <= y:
            s = max(0., (t-x)/(y-x))
            return a+(b-a)*s*s*(3-2*s)
    return keys[-1][1]


def timeline(name, steps, stops):
    holds = {0:40, stops[0]:34, stops[1]:34, stops[2]:40, **HOLDS[name]}
    return [(s, f/2, holds.get(s,0) if f == 0 else 0) for s in range(steps+1)
            for f in range(1 if s == steps else 2)]


def configure(model):
    model.vis.global_.fovy = 48
    model.vis.quality.shadowsize = 3072
    model.vis.map.znear = .02
    model.vis.map.zfar = 12
    data = mj.MjData(model)
    # SDD-148 survey rest pose. The base is a four-coordinate omnidirectional cart.
    for door in ("E1_right","E1_left","W1_right","W1_left"):
        data.joint(door).qpos[0] = 1.55
    for suffix in ("","_2"):
        rest = dict(Pitch=3., Elbow=3., Wrist_Pitch=.8, Wrist_Roll=1.57, Jaw=.2,
                    Rotation=-.4 if suffix else .4)
        for joint, value in rest.items():
            data.joint(joint+suffix).qpos[0] = value
    data.joint("head_tilt_joint").qpos[0] = math.pi/3
    return data


def lighting(scene, xyz):
    fill = scene.lights[0]
    fill.ambient[:] = [.55,.565,.59]
    fill.diffuse[:] = [.33,.33,.34]
    fill.specular[:] = .1
    key = scene.lights[1]
    key.type = mj.mjtLightType.mjLIGHT_DIRECTIONAL
    key.pos[:] = xyz + [1.25,.62,2.5]
    key.dir[:] = np.array([-1.25,-.62,-2.4])/2.78
    key.ambient[:] = 0.
    key.diffuse[:] = [.34,.325,.30]
    key.specular[:] = .14
    key.attenuation[:] = [1,0,0]
    key.castshadow = True
    key.headlight = False
    scene.nlight = 2


def frame(renderer, data, model, name, xyz, t, yaw):
    cam = mj.MjvCamera()
    # Raise the trailing camera before the E2 cabinet so the terminal turn stays visible.
    lift = ease([(0,0), (157,0), (184,1)], t) if name == "atrium" else 0.
    cam.elevation = -23-33*lift
    cam.distance = 2.94-.66*lift
    angle = ease(CAMERA[name], t)
    cam.azimuth = yaw+angle
    rad = math.radians(cam.azimuth)
    cam.lookat[:] = xyz + [.23*math.cos(rad), .23*math.sin(rad), .72]
    # Orient the cart for viewing. The recorded path does not include measured yaw.
    heading = math.radians(yaw + ease(FACING[name], t))
    data.qpos[:4] = [*xyz[:2], heading, xyz[2]-.0015]
    mj.mj_forward(model, data)
    model.stat.center[:] = xyz
    model.vis.map.shadowclip = .6
    renderer.update_scene(data, camera=cam)
    lighting(renderer.scene, xyz)
    return renderer.render()


def samples(renderer, model, data, name, coords, stops, yaw, interval):
    count = len(coords)-1
    numbers = sorted(set(range(0,count+1,interval)) | set(stops) | set(HOLDS[name]))
    cols = 5
    image = np.zeros((((len(numbers)+cols-1)//cols)*162,cols*288,3),dtype="uint8")
    for slot, s in enumerate(numbers):
        rgb = frame(renderer, data, model, name, coords[s], s, yaw)
        tile = cv2.resize(rgb[:,:,::-1], (288,162), interpolation=cv2.INTER_AREA)
        cv2.putText(tile,str(s),(4,16),cv2.FONT_HERSHEY_SIMPLEX,.5,(0,255,255),1,cv2.LINE_AA)
        y, x = (slot//cols)*162, (slot%cols)*288
        image[y:y+162,x:x+288] = tile
        if s == 0:
            cv2.imwrite(str(WORK/(name+"-opening.jpg")), rgb[:,:,::-1])
    cv2.imwrite(str(WORK/(name+"-inspect.jpg")), image)
    print("preview", name, len(numbers), flush=True)


def mapping(name, coords, stops):
    shots = timeline(name, len(coords)-1, stops)
    steps = [s for s, _, pause in shots for _ in range(1+pause)]
    check(sorted(set(steps)) == list(range(TRIALS[name][1]+1)), "missing grid step")
    return dict(fps=FPS, steps=steps)


def validate_video(path, frames, probe):
    result = subprocess.run(
        [probe, "-v", "error", "-show_streams", "-of", "json", str(path)],
        check=True, capture_output=True)
    video, = json.loads(result.stdout)["streams"]
    check((video["codec_name"], video["pix_fmt"], video["width"], video["height"]) ==
          ("h264", "yuv420p", WIDTH, HEIGHT), "unsupported format")
    check(video["avg_frame_rate"] == f"{FPS}/1" and int(video["nb_frames"]) == frames, "wrong timeline")
    raw = path.read_bytes()
    check(0 < raw.find(b"moov") < raw.find(b"mdat"), "missing faststart")
    return hashlib.sha256(raw).hexdigest()


def export(renderer, model, data, name, coords, stops, yaw, args):
    path = WORK / (name + ".mp4")
    poster = WORK / (name + ".webp")
    cmd = [args.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS),
           "-i", "pipe:0", "-an", "-c:v", "libx264", "-threads", "4", "-preset", "medium",
           "-profile:v", "high", "-crf", "17", "-pix_fmt", "yuv420p", "-g", str(FPS),
           "-movflags", "+faststart", "-map_metadata", "-1", str(path)]
    expected = mapping(name, coords, stops)
    sent = []
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as process:
        for s, part, pause in timeline(name, len(coords)-1, stops):
            xyz = coords[s] if not part else (coords[s]+coords[s+1])*.5
            pixels = frame(renderer, data, model, name, xyz, s+part, yaw)
            if not sent:
                check(cv2.imwrite(str(poster), pixels[:,:,::-1], [cv2.IMWRITE_WEBP_QUALITY, 96]), "poster")
            raw = pixels.tobytes()
            for _ in range(1+pause):
                process.stdin.write(raw)
                sent.append(s)
        process.stdin.close()
        check(process.wait() == 0, "video encode")
    check(sent == expected["steps"], "frame alignment")
    digest = validate_video(path, len(sent), args.ffprobe)
    print(name, len(sent), digest, flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    poster.replace(OUT / poster.name)
    path.replace(OUT / path.name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--assets", type=Path, required=True)
    p.add_argument("--lib", type=str, action="append", default=[])
    p.add_argument("--ffmpeg", default="ffmpeg")
    p.add_argument("--ffprobe", default="ffprobe")
    p.add_argument("--preview", type=int, metavar="GRID_INTERVAL")
    p.add_argument("--case", choices=TRIALS, action="append")
    args = p.parse_args()
    global mj, np, cv2
    sys.path[:0] = args.lib
    import mujoco as mj
    import numpy as np
    import cv2
    WORK.mkdir(parents=True, exist_ok=True)
    raw = read(ROOT/"docs/site/trek-map.js", MAP, lf=True).decode()
    trials = json.loads(raw.removeprefix("window.TREK_MAP = ").strip().removesuffix(";"))["scenes"]
    site, = args.assets.glob("SDD142-*/field-strict")
    xml, = args.assets.glob("SDD133-*/sdd130-mjcf/final/xlerobot-rig148.xml")
    read(xml, MJCF)
    meta = json.loads(read(site/"field.json", FIELD))
    height = read(site/"height.bin", meta["files"]["height.bin"])
    routes = {name: world(trials[name], meta, height) for name in args.case or TRIALS}
    for name, (coords, stops, _) in routes.items():
        check((trials[name]["building"], len(coords)-1) == TRIALS[name], "wrong trial")
        if not args.preview:
            output = WORK / (name + ".json")
            output.write_text(json.dumps(mapping(name, coords, stops), separators=(",", ":"))+"\n",
                              encoding="utf-8", newline="\n")
    model = mj.MjModel.from_xml_path(str(xml))
    data = configure(model)
    with mj.Renderer(model, width=WIDTH, height=HEIGHT, max_geom=30000) as renderer:
        for name, route in routes.items():
            if args.preview:
                samples(renderer, model, data, name, *route, args.preview)
            else:
                export(renderer, model, data, name, *route, args)


if __name__ == "__main__":
    main()
