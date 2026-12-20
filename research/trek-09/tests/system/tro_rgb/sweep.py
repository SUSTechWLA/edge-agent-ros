"""SDD-173 fixed-axis two-camera baseline sweep on new graphs."""
from collections import Counter
from hashlib import sha256
from math import sin, cos
from pathlib import Path
import argparse
import gzip
import json
import random
import sys

from .camera import layout, capture
from .study import ROOT, sign_reader, trial, score, sources, require, wire

OFFSETS = (0, 69, 138, 207, 276)
SEEDS = range(173100, 173164)


def optics(seed, node, baseline, post):
    rng = random.Random(seed * 50 + int(node))
    z = rng.uniform(.50, 1.04)
    dx = rng.uniform(-.032, .032) - baseline / 1000
    yaw, light, rho = rng.uniform(-.83, .83), rng.uniform(.58, 1.1), rng.uniform(.32, .68)

    def project(x):
        return 96 + 190 * (dx + x*cos(yaw))/(z + x*sin(yaw))

    left, right = (project(x) for x in (-.122, .122))
    code = sorted(project(x) for x in (-.122*59/119, .122*59/119))
    centre = round(96 + 190 * (dx - baseline/1000 * (1/rho-1))/z)
    half = round(190 * .011 / (rho*z))
    flags = dict(outside=not 0 <= project(0) < 192, clipped=min(left, right) < 0 or max(left, right) > 191,
                 overlap=post and centre+half >= code[0] and centre-half <= code[1])
    return z, dx, yaw, light, centre, half, flags


def second(seed, node, obj, selected, baseline):
    """Re-project from the new camera with the same noise as shot 2 of the initial study."""
    import numpy as np
    import cv2
    z, dx, yaw, light, centre, half, flags = optics(seed, node, baseline, node == selected)
    img = np.full((144, 192, 3), 142, np.uint8)
    if obj:
        lib = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        board = np.full((120, 120, 3), 34, np.uint8)
        board[:, :, ("blue", "green", "red").index(obj["group"])] = 217
        board[17:103, 17:103] = 254
        board[30:90, 30:90] = cv2.aruco.generateImageMarker(lib, int(obj["id"][1:]), 60)[:, :, None]
        projected = []
        for x, y in ((-.122, -.122), (.122, -.122), (.122, .122), (-.122, .122)):
            scale = 190 / (z + x*sin(yaw))
            projected.append([96 + scale*(dx + x*cos(yaw)), 72 + scale*y])
        h = cv2.getPerspectiveTransform(np.float32([[0,0],[119,0],[119,119],[0,119]]), np.float32(projected))
        cv2.warpPerspective(board, h, (192, 144), dst=img, borderMode=cv2.BORDER_TRANSPARENT)
        if node == selected:
            img[:, max(0, centre-half):max(0, centre+half+1)] = 89
    gen = np.random.default_rng(seed * 150 + 3 * int(node) + 2)
    noise = gen.normal(0, 3, (144, 192, 1))
    frame = np.clip(light * cv2.GaussianBlur(img, (3, 3), .5) + noise, 0, 255).astype("uint8")
    if baseline == 69:
        require(np.array_equal(frame, capture(seed, node, obj, selected, "post", 2)), "camera_disagreement")
    return frame, flags


def generate(reader):
    def sample(frame):
        return [sha256(frame.tobytes()).hexdigest(), reader.read(frame)]

    for seed in SEEDS:
        world, selected = layout(seed)
        objects = {v["node"]: v for v in world["entities"]}
        first = {n: sample(capture(seed, n, objects.get(n), selected, "post", 0)) for n in world["edges"]}
        for baseline in OFFSETS:
            table = {}
            for n in first:
                frame, flags = second(seed, n, objects.get(n), selected, baseline)
                table[n] = [first[n], None, sample(frame)]
            order = trial(table, seed, f"post{baseline}", True, "shift")
            yield dict(images=table, order=order)


def review(rows):
    counts, outcomes = {}, {}
    require(len(rows) == len(SEEDS)*len(OFFSETS), "missing")
    for i, row in enumerate(rows):
        seed, b = SEEDS[i//len(OFFSETS)], OFFSETS[i%len(OFFSETS)]
        world, selected = layout(seed)
        r, images = row["order"], row["images"]
        require(r["task"] == f"rgb-{seed}-post{b}-1-shift" and r["seed"] == seed and r["edit"] is True
                and r["arm"] == "shift" and r["regime"] == f"post{b}", "study_cell")
        require(set(images) == set(world["edges"]), "capture_set")
        reference = rows[i-i%len(OFFSETS)]["images"]
        require(all(images[n][0] == reference[n][0] for n in images), "reference")
        flags = optics(seed, selected, b, True)[-1]
        result = score(images, r)
        t = counts.setdefault(str(b), Counter())
        t.update(result)
        t.update(flags)
        if not result["delivered"]:
            t.update({"failed_"+k: int(v) for k, v in flags.items()})
            t["unexplained"] += int(not any(flags.values()))
        outcomes[seed, b] = result["delivered"]
    comparison = {}
    for a, b in [(138, 69), (276, 138)]:
        delta = [outcomes[s, a]-outcomes[s, b] for s in SEEDS]
        rng = random.Random(173)
        boot = sorted(sum(rng.choices(delta, k=len(SEEDS)))/len(SEEDS) for _ in range(10000))
        comparison[f"{a}-{b}"] = dict(win=delta.count(1), loss=delta.count(-1), interval=[boot[249], boot[9749]])
    return dict(counts=counts, paired=comparison)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("run", "review", "regenerate"))
    p.add_argument("directory", type=Path)
    p.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-rgb")
    args = p.parse_args()
    path = args.directory/"sweep.json.gz"
    report = args.directory/"sweep.json"
    hashes = sources()
    hashes["sweep.py"] = sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if args.action != "review":
        sys.path.insert(0, str(args.deps))
        import cv2
        import numpy as np
        require((cv2.__version__, np.__version__) == ("4.12.0", "2.2.6"), "dependencies")
        cv2.setNumThreads(1)
        data = wire(list(generate(sign_reader.Reader())))
        if args.action == "regenerate":
            require(data == gzip.decompress(path.read_bytes()), "regeneration")
        else:
            args.directory.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(gzip.compress(data, mtime=0))
    result = dict(sources=hashes, sha256=sha256(path.read_bytes()).hexdigest(),
                  **review(json.loads(gzip.decompress(path.read_bytes()))))
    if args.action == "run":
        with report.open("x", encoding="utf8") as out:
            out.write(json.dumps(result, indent=2)+"\n")
    require(result == json.loads(report.read_bytes()), "report")
    print(result["counts"], result["paired"])


if __name__ == "__main__":
    main()
