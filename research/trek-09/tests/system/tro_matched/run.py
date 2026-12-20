"""SDD-171. Run the fixed orders in separate child processes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import platform
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from tests.system.tro_mission.run import sources as mission_sources
from tests.system.tro_rua.__main__ import ROOT, expected_sources, local_sources, verify_upstream
from tests.system.tro_rua.component import dump
from tests.system.tro_mission.world import require
from .station import design, trial

HERE = Path(__file__).resolve().parent
VERSION = "trek.matched.orders.v1"


def sources():
    own = {}
    for name in ("__init__.py", "run.py", "controller.py", "station.py"):
        path = HERE/name
        own[path.relative_to(ROOT).as_posix()] = sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return {**local_sources(), **mission_sources(), **own}


def execute(src, out, jobs):
    require(1 <= jobs <= 4, "workers")
    meta = dict(schema=VERSION, source_base="b584fa7fe28db7c5446112bde06994967a25dad5",
                packages=verify_upstream(src), upstream=expected_sources(), local=sources(),
                python=platform.python_version(), host=platform.system(), jobs=jobs, design=design())
    out.mkdir(parents=True, exist_ok=False)
    dump(out/"manifest.json", meta)
    with tempfile.TemporaryDirectory() as tmp:
        def one(spec):
            row = trial(spec, src, Path(tmp))
            dump(out/(spec["trial_id"]+"-"+spec["method"]+".json"), row)
            return row["audit"]["success"]

        with ThreadPoolExecutor(max_workers=jobs) as executor:
            passed = []
            for ok in executor.map(one, meta["design"]):
                passed.append(ok)
                if len(passed) % 18 == 0:
                    print(len(passed), "orders,", sum(passed), "completed", flush=True)
    require(sources() == meta["local"] and verify_upstream(src) == meta["packages"], "changed_sources")
    payloads = {p.name: p.read_bytes() for p in sorted(out.glob("*.json"))}
    hashes = {k: sha256(v).hexdigest() for k, v in payloads.items()}
    dump(out/"hashes.json", hashes)
    with ZipFile(out/"records.zip", "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in payloads.items():
            archive.writestr(name, data)
        archive.writestr("hashes.json", (out/"hashes.json").read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--src", default=ROOT/".ci-results/tro-rua", type=Path)
    parser.add_argument("--jobs", default=3, type=int)
    args = parser.parse_args()
    execute(args.src.resolve(), args.out.resolve(), args.jobs)
