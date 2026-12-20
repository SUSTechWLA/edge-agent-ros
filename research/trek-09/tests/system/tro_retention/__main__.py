"""Run a complete split or independently replay its saved records."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import platform

from .experiment import compare, require, run_layout, summarize
from .layout import DEV, TEST

ROOT = Path(__file__).resolve().parents[3]
SOURCES = (
    "tests/system/tro_retention/__init__.py", "tests/system/tro_retention/__main__.py",
    "tests/system/tro_retention/layout.py", "tests/system/tro_retention/experiment.py",
    "tests/system/sdd140_learning.py", "navigation/landmark_route.py", "navigation/route_experience.py",
    "navigation/grid_corridor.py", "navigation/planner.py", "navigation/route_display.py",
    "navigation/ackermann_planner.py", "exploration/survey_strategy.py", "exploration/survey_grid.py",
    "exploration/survey_route.py", "edge_contracts/occupancy.py", "edge_contracts/navigation.py",
    "edge_contracts/semantic_costmap.py", "edge_contracts/fast_grid_native.py", "edge_contracts/nav2_planner.py")
SCHEMA = "trek.route_retention.v1"
VERSION = "1.0.0"


def sources():
    return {name: hashlib.sha256((ROOT/name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in SOURCES}


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def run(output, dev=False):
    output.mkdir(exist_ok=False, parents=True)
    seeds = DEV if dev else TEST
    code = sources()
    records = [run_layout(seed) for seed in seeds]
    require(sources() == code, "source_changed")
    payload = gzip.compress(encode(records), mtime=0)
    report = dict(schema=SCHEMA, version=VERSION, split="dev" if dev else "test",
                  seeds=list(seeds), implementation=code,
                  python=platform.python_version(), host=platform.system(), grid_backend="python",
                  sha256=hashlib.sha256(payload).hexdigest(), summary=summarize(records))
    (output/"records.json.gz").write_bytes(payload)
    (output/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf8")
    return report


def load_records(output, dev=False):
    report = json.loads((output/"report.json").read_bytes())
    require(report["schema"] == SCHEMA and report["version"] == VERSION and
            report["grid_backend"] == "python" and report["implementation"] == sources(), "version")
    seeds = DEV if dev else TEST
    require(report["split"] == ("dev" if dev else "test") and report["seeds"] == list(seeds), "split")
    payload = (output/"records.json.gz").read_bytes()
    require(hashlib.sha256(payload).hexdigest() == report["sha256"], "digest")
    records = json.loads(gzip.decompress(payload))
    require([r["data"]["seed"] for r in records] == list(seeds), "layouts")
    return report, records


def verify(output, dev=False):
    report, records = load_records(output, dev)
    for item in records:
        compare(item, run_layout(item["data"]["seed"]))
    require(encode(report["summary"]) == encode(summarize(records)), "summary")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "verify"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--dev", action="store_true", help="Only seeds 101 and 102")
    args = parser.parse_args()
    result = (run if args.action == "run" else verify)(args.output, args.dev)
    print(result["sha256"], result["summary"]["cells"], result["summary"]["paired"])
