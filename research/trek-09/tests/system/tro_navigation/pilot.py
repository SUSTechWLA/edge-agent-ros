"""Run the preallocated Wiki06 inspection diagnostic on isolated child processes."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import gzip
from hashlib import sha256
import json
from pathlib import Path
import platform
from random import Random
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from tests.system.sdd161_world import World
from .__main__ import ROOT, encode, manifest
from .discovery import require
from .inspection import ORDER

PLAN = Path(__file__).with_name("planned-pilot.csv")
SCENES = dict(E2="atrium", Hall="detour", W2="recharge")
EXCLUDE, PRIORITY = "东区的会议室先别去了，其他照旧。", "优先检查西区。"
EDITS = dict(original=[], exclude_east=[EXCLUDE], priority_west=[PRIORITY], both=[EXCLUDE, PRIORITY])


def design():
    with PLAN.open(encoding="utf-8-sig") as stream:
        rows = [dict(trial=r["trial_id"], pair=r["pair_id"], scene=SCENES[r["layout"]], method=r["method"],
                     instruction=r["instruction"], fault=r["restart"] == "after_charge_effect",
                     trigger="accepted") for r in csv.DictReader(stream)]
    require(len(rows) == 96 and len({r["trial"] for r in rows}) == len(rows), "wrong_plan")
    for i in range(0, 96, 4):
        block = rows[i:i+4]
        Random(167000+i).shuffle(block)
        rows[i:i+4] = block
    rows.extend(dict(r, trial="POST-"+r["trial"], trigger="post_inspection")
                for r in rows[:] if not r["fault"] and r["method"] == "trek")
    return rows


class Child:
    def __init__(self, path, task, method):
        self.args = [sys.executable, "-B", "-E", "-s", "-m", "tests.system.tro_navigation.pilot_worker",
                     str(path), task, method]
        self.worker = None

    def read(self):
        return json.loads(self.worker.stdout.readline())

    def launch(self):
        self.worker = subprocess.Popen(self.args, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return self.read()

    def call(self, kind, key, **data):
        self.worker.stdin.write(encode(dict(kind=kind, request_id=key, **data)) + b"\n")
        self.worker.stdin.flush()
        return self.read()

    def stop(self, crash=False):
        if self.worker is None:
            return
        if crash:
            self.worker.kill()
        self.worker.stdin.close()
        code = self.worker.wait(timeout=10)
        self.worker.stdout.close()
        self.worker = None
        return code


def run(plan):
    world = World(plan["scene"])
    trial = plan["trial"]
    task = sha256(trial.encode()).hexdigest()[:20]
    records, trigger, restart, receipt = [], None, None, None
    edits = EDITS[plan["instruction"]]
    start = perf_counter_ns()
    def elapsed():
        return (perf_counter_ns()-start)//1000
    with TemporaryDirectory(prefix="t167-") as directory:
        child = Child(Path(directory)/"pilot.sqlite", task, plan["method"])
        try:
            require(child.launch() == {"ready": True}, "checkpoint_not_empty")
            child.call("start", "start", text=ORDER)
            status, report = "timeout", None
            for i in range(2049):
                if elapsed() > 120000000:
                    break
                view = world.observe()
                reply = child.call("step", f"step-{i}", observation=view, receipt=receipt)
                cmd = reply["command"]
                if cmd is None:
                    report, status = reply["report"], reply["status"]
                    break
                world.accept(cmd)
                record = dict(cmd=cmd, accepted_us=elapsed(),
                              view_hash=sha256(encode(view)).hexdigest()[:24])
                if i == 0 and edits and plan["trigger"] == "accepted":
                    trigger = dict(frame=i, reply=child.call("edit", "edit", edits=edits), at_us=elapsed())
                receipt = world.finish()
                record.update(effect_us=elapsed(), event=receipt["event_id"])
                records.append(record)
                if (cmd["kind"] == "inspect" and edits and plan["trigger"] == "post_inspection"
                        and trigger is None):
                    trigger = dict(frame=i, reply=child.call("edit", "edit", edits=edits, receipt=receipt),
                                   at_us=elapsed())
                    receipt = None
                if cmd["kind"] == "charge" and restart is None and plan["fault"]:
                    # The accepted operation has taken effect. No receipt crosses the crash.
                    receipt = None
                    exit_code = child.stop(crash=True)
                    restored = child.launch()
                    restart = dict(frame=i, code=exit_code, restored=restored, boot_us=elapsed())
                    if not restored["pending"]:
                        status = "unresolved_charge"
                        break
                    receipt = world.query(restored["pending"])
                    require(receipt is not None, "missing_reconciliation")
                    restart.update(event=receipt["event_id"], settled_us=elapsed())
            end = elapsed()
        finally:
            child.stop()
    return dict(plan=plan, task=task, records=records, trigger=trigger, restart=restart, queries=world.queries,
                report=report, status=status, elapsed_us=end)


def sources():
    files = [PLAN, Path(__file__), Path(__file__).with_name("pilot_worker.py"),
             ROOT/"navigation/open_floor/journal.py"]
    return {**manifest("inspection"), **{p.relative_to(ROOT).as_posix():sha256(
        p.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in files}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=3, choices=range(1, 5))
    args = parser.parse_args()
    rows = design()
    output = args.output
    output.mkdir(exist_ok=False, parents=True)
    source = sources()
    meta = dict(plan=rows, schema="trek.sdd167.pilot.v1", sources=source, python=sys.version,
                platform=platform.platform(), workers=args.workers, instruction=ORDER, edits=EDITS)
    (output/"design.json").write_bytes(encode(meta)+b"\n")
    hashes = {}
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        jobs = [executor.submit(run, plan) for plan in rows]
        for i, job in enumerate(as_completed(jobs)):
            row = job.result()
            name = row["plan"]["trial"]+".json.gz"
            content = gzip.compress(encode(row), mtime=0)
            (output/name).write_bytes(content)
            hashes[name] = sha256(content).hexdigest()
            print(i+1, name, row["status"], len(row["records"]), row["elapsed_us"]//1000, flush=True)
    require(source == sources(), "source_drift")
    (output/"hashes.json").write_bytes(encode(hashes)+b"\n")


if __name__ == "__main__":
    main()
