"""SDD-173 AC-5. Replay all AC-4 orders, removing only the second-frame post."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import argparse
import gzip
import json
import sys

from . import sweep
from .camera import layout
from .study import ROOT, require, score, sign_reader, trial, wire


def baseline(folder):
    raw = (folder / "sweep.json.gz").read_bytes()
    ref = json.loads((folder / "sweep.json").read_bytes())
    files = sweep.sources()
    for module in (Path(sweep.__file__), Path(__file__)):
        files[module.name] = sha256(module.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    rows = json.loads(gzip.decompress(raw))
    digest = sha256(raw).hexdigest()
    require(ref == dict(sources={k: v for k, v in files.items() if k != "counterfactual.py"},
                        sha256=digest, **sweep.review(rows)), "reference_changed")
    return rows, dict(sources=files, sweep_sha256=digest)


def generate(rows, reader):
    def sample(frame):
        return [sha256(frame.tobytes()).hexdigest(), reader.read(frame)]

    for row in rows:
        old = row["order"]
        seed, b = old["seed"], int(old["regime"][4:])
        scene, selected = layout(seed)
        obj = next(x for x in scene["entities"] if x["node"] == selected)
        images = deepcopy(row["images"])
        original, _ = sweep.second(seed, selected, obj, selected, b)
        require(wire(sample(original)) == wire(images[selected][2]), "reference_pixels")
        # None cannot match any string node. All other rendering inputs are identical.
        modified, _ = sweep.second(seed, selected, obj, None, b)
        images[selected][2] = sample(modified)
        order = trial(images, seed, f"remove{b}", True, "shift")
        yield dict(images=images, order=order)


def pair(old, new):
    previous, current = old["order"], new["order"]
    seed, b = previous["seed"], int(previous["regime"][4:])
    require(current["seed"] == seed and current["regime"] == f"remove{b}"
            and current["edit"] is True and current["arm"] == "shift"
            and current["task"] == f"rgb-{seed}-remove{b}-1-shift", "wrong_pair")
    world, selected = layout(seed)
    expected = deepcopy(old["images"])
    original = expected[selected][2]
    changed = new["images"][selected][2]
    require(len(changed) == 2 and len(changed[0]) == 64, "capture")
    expected[selected][2] = changed
    require(wire(expected) == wire(new["images"]), "other_frames")
    same = original[0] == changed[0]
    require(not same or original == changed, "same_pixels")
    results = [score(row["images"], row["order"]) for row in (old, new)]
    before, after = results
    require(before["frames"] == after["frames"] == 2 * len(world["edges"]), "budget")
    require(not same or before == after, "identical_input")
    return b, seed, same, before, after


def summarize(reference, rows):
    require(len(reference) == len(rows) == 320, "incomplete")
    report = {}
    for old, new in zip(reference, rows):
        b, seed, same, before, after = pair(old, new)
        cell = report.setdefault(str(b), dict(n=0, original=0, delivered=0, identical=0,
            gained=[], lost=[], still_failed=[], frames=0, moves=0, missed=0,
            duplicates=0, extra=0, wrong_report=0, blocked=0))
        cell["n"] += 1
        cell["original"] += before["delivered"]
        cell["identical"] += int(same)
        for key in ("delivered", "frames", "moves", "missed", "extra", "duplicates", "wrong_report", "blocked"):
            cell[key] += after[key]
        if before["delivered"] != after["delivered"]:
            cell["gained" if after["delivered"] else "lost"].append(seed)
        elif not after["delivered"]:
            cell["still_failed"].append(seed)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "review", "regenerate"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--deps", type=Path, default=ROOT / ".ci-results/tro-rgb")
    args = parser.parse_args()
    path = args.folder / "counterfactual.json.gz"
    report = args.folder / "counterfactual.json"
    reference, identity = baseline(args.folder)
    if args.action != "review":
        sys.path.insert(0, str(args.deps))
        import cv2
        import numpy as np
        require((cv2.__version__, np.__version__) == ("4.12.0", "2.2.6"), "dependencies")
        cv2.setNumThreads(1)
        data = wire(list(generate(reference, sign_reader.Reader())))
        if args.action == "regenerate":
            require(gzip.decompress(path.read_bytes()) == data, "regeneration")
        else:
            with path.open("xb") as out:
                out.write(gzip.compress(data, mtime=0))
    raw = path.read_bytes()
    counts = summarize(reference, json.loads(gzip.decompress(raw)))
    result = dict(**identity, sha256=sha256(raw).hexdigest(), counts=counts)
    if args.action == "run":
        with report.open("x", encoding="utf8") as out:
            out.write(json.dumps(result, indent=2)+"\n")
    require(json.loads(report.read_bytes()) == result, "report")
    for b, c in counts.items():
        print(b, c["original"], c["delivered"], len(c["gained"]), c["lost"],
              len(c["still_failed"]), c["identical"])


if __name__ == "__main__":
    main()
