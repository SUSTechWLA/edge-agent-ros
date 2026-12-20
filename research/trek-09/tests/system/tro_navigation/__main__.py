"""SDD-167. Create fresh runs or reconstruct every outcome from a recorded trace."""
import argparse
import gzip
from hashlib import sha256
from itertools import combinations
import json
import os
from pathlib import Path
import platform
from random import Random
import sys
from unittest.mock import patch

from . import discovery
from .discovery import require

ROOT = Path(__file__).resolve().parents[3]
COMMON = ["edge_contracts/occupancy.py", "edge_contracts/fast_grid_native.py",
          "exploration/frontier.py", "exploration/survey_strategy.py", "navigation/open_floor/revisit.py",
          __file__, discovery.__file__]
FLOOR = ["navigation/open_floor/__init__.py", "navigation/open_floor/policy.py",
         "edge_contracts/open_floor.py", "edge_contracts/patrol_work_order.py",
         "edge_contracts/trace_content.py", "tests/system/sdd161_world.py",
         "tests/system/sdd155_world.py", "tests/system/sdd155_extract.py", "docs/evidence/sdd155/floors.json",
         "tests/system/tro_navigation/inspection.py"]


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def manifest(study):
    paths = [ROOT / path for path in COMMON + (FLOOR if study == "inspection" else [])]
    return {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in paths}


def paired(data, arm, control, scenes, seeds):
    delta, saved = [], []
    for seed in seeds:
        cluster = []
        for scene in scenes:
            a, b = (data[seed, scene, key] for key in (arm, control))
            x, y = (r["status"] == "found" for r in (a, b))
            cluster.append(int(x)-int(y))
            if x and y:
                saved.append(b["steps"]-a["steps"])
        delta.append(cluster)
    # Sample whole maps within each topology stratum. Keep static and dynamic together.
    count = len(delta)*len(scenes)
    effects = [sum(cluster) for cluster in delta]
    rng = Random(167030)
    dist = sorted((sum(rng.choices(effects[:32], k=32)) + sum(rng.choices(effects[32:], k=32)))/count
                  for _ in range(10000))
    changes = [v for c in delta for v in c]
    return dict(arm=arm, control=control, pairs=count, both_success=len(saved), gained=changes.count(1),
                lost=changes.count(-1), both_fail=changes.count(0)-len(saved),
                delta=sum(effects)/count, ci95=[dist[249], dist[9749]], steps_saved_both=sum(saved))


def discovery_summary(rows):
    data = {(r["seed"], r["scene"], r["arm"]): r for r in rows}
    confirm = rows[0]["seed"] in discovery.FRESH_SEEDS
    arms = discovery.CONFIRM_ARMS if confirm else discovery.ARMS
    seeds = discovery.FRESH_SEEDS if confirm else discovery.SEEDS
    out = {}
    for name, scenes in [("both", discovery.SCENES), ("static", ["static"]), ("reopen", ["reopen"])]:
        results = {}
        for arm in arms:
            trials = [r for r in rows if r["arm"] == arm and r["scene"] in scenes]
            times = [t for r in trials for t in r["first_seen"] if t is not None]
            results[arm] = dict(trials=len(trials), success=sum(r["status"] == "found" for r in trials),
                                detected=len(times), halfway=sum(t <= 48 for t in times),
                                unsafe=sum(r["status"] == "unsafe" for r in trials),
                                timeouts=sum(r["status"] == "timeout" for r in trials),
                                steps=sum(r["steps"] for r in trials), waits=sum(r["waits"] for r in trials),
                                closed_seen=sum(r["closed_seen"] for r in trials),
                                reopened_seen=sum(r["reopened_seen"] for r in trials))
        out[name] = dict(results=results, pairs=[paired(data, a, b, scenes, seeds)
                                               for b, a in combinations(arms, 2)])
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["run", "review"])
    parser.add_argument("study", choices=["discovery", "confirmation", "inspection"])
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.study == "inspection":
        from . import inspection as study
        summarize = study.summary
    else:
        study, summarize = discovery, discovery_summary
    folder = args.output
    source = manifest(args.study)
    schema = "trek.sdd167."+args.study+".v1"
    keys = list(study.design(True) if args.study == "confirmation" else study.design())
    raw, report = folder / "trials.jsonl.gz", folder / "summary.json"
    if args.mode == "run":
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "design.json").write_bytes(encode(dict(schema=schema, keys=keys, sources=source,
            python=sys.version, platform=platform.platform(), native_grid=False)) + b"\n")
        with raw.open("xb") as stream, gzip.GzipFile(fileobj=stream, mode="wb", mtime=0) as f:
            for i, key in enumerate(keys):
                f.write(encode(study.trial(*key))+b"\n")
                if (i+1) % 12 == 0:
                    print(f"{args.study} {i+1}/{len(keys)}", flush=True)
    spec = (folder / "design.json").read_bytes()
    details = json.loads(spec)
    require(details["schema"] == schema and encode(details["keys"]) == encode(keys), "changed_design")
    rows = []
    with gzip.open(raw, "rb") as f:
        for key in keys:
            row = json.loads(f.readline())
            expected = study.trial(*key, replay=row)
            require(encode(expected) == encode(row), "replay_mismatch")
            rows.append(row)
        require(not f.readline(), "unexpected_trial")
    require(source == manifest(args.study), "source_drift")
    if source != details["sources"]:
        require(args.mode == "review", "changed_inputs")
        print("Source differs from the archived run; only the recorded outcomes are being audited.")
    result = dict(schema=schema, n=len(rows), design_sha256=sha256(spec).hexdigest(),
                  archive_sha256=sha256(raw.read_bytes()).hexdigest(), summary=summarize(rows))
    if args.mode == "run":
        with report.open("xb") as fp:
            fp.write(json.dumps(result, indent=2, ensure_ascii=False).encode()+b"\n")
    require(encode(result) == encode(json.loads(report.read_bytes())), "incorrect_summary")
    print(args.study, len(rows), result["archive_sha256"], "verified")


if __name__ == "__main__":
    with patch.dict(os.environ, EDGE_DISABLE_NATIVE_GRID="1"):
        main()
