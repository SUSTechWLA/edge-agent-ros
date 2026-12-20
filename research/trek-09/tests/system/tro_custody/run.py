"""SDD-170. Actor remains alive while the planner process is forcibly restarted."""
import argparse
from copy import deepcopy
import gzip
from hashlib import sha256
from itertools import product
import json
import multiprocessing as mp
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .consumer import BINDING, METHODS, STAGES, Journal, require, worker

ROOT = Path(__file__).resolve().parents[3]


def design():
    for i, (initial, mass, edit, crash) in enumerate(
            product(("drop", "other"), (.020, .026), (False, True), (False, True))):
        for method in METHODS:
            yield dict(task=f"C{i:02d}-{method}", initial=initial, mass=mass,
                       edit=edit, crash=crash, method=method, fault="")
    for fault in ("wrong_id", "missing", "wrong_tray"):
        yield dict(task="fault-" + fault, initial="drop", mass=.020,
                   edit=True, crash=True, method="trek", fault=fault)


def version():
    files = ["navigation/open_floor/journal.py"] + [
        "tests/system/" + name + ".py" for name in (
            "sdd106_arm_fixture", "sdd106_payload", "sdd107_station", "tro_custody/run",
            "tro_custody/consumer", "tro_custody/station")]
    return {name: sha256((ROOT/name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for name in files}


def episode(scene, rig, db):
    task, fault = scene["task"], scene["fault"]
    receipts, actions, queries, checks, processes = {}, [], [], [], []
    replacement = {"drop": "other", "other": "drop"}[scene["initial"]] if scene["edit"] else None
    record = dict(scene=scene, initial=rig.measure(), trays=rig.trays, actions=actions,
                  queries=queries, inspections=checks, processes=processes, amendment=None)
    ctx = mp.get_context("spawn")
    for step in range(2):
        conn, child = ctx.Pipe()
        proc = ctx.Process(target=worker, args=(db, task, child))
        proc.start()
        child.close()
        processes.append(dict(pid=proc.pid))
        try:
            while True:
                require(conn.poll(25), "timeout")
                kind, value = conn.recv()
                if kind in ("start", "reopen"):
                    require(value == proc.pid and kind == ("reopen" if step else "start"), "process")
                    reply = dict(initial=scene["initial"], method=scene["method"]) if not step else None
                elif kind == "act":
                    cmd = value
                    op = cmd["operation_id"]
                    require(op not in receipts and cmd["task_id"] == task and cmd["binding"] == BINDING
                            and cmd["stage"] == STAGES[len(actions)], "admission")
                    frames = rig.execute(cmd)
                    measured = frames[-1]
                    gripped = (set(measured["contacts"]) == {"fixed", "moving"}
                               and measured["xyz"][2] > .138)
                    reply = dict(command=cmd, status="applied", ns=measured["ns"], gripped=gripped)
                    receipts[op] = reply
                    actions.append(dict(pid=proc.pid, receipt=reply, frames=frames))
                    if scene["crash"] and cmd["stage"] == "release" and not step:
                        # Receipt exists at the station but has not crossed the pipe.
                        proc.kill()
                        proc.join(10)
                        require(proc.exitcode not in (None, 0), "kill")
                        with Journal(db) as ledger:
                            record["at_crash"] = ledger.load(task)
                            record["event_at_crash"] = ledger.events(task)[-1]["event_id"]
                        break
                elif kind == "lifted":
                    reply = replacement
                    if reply:
                        record["amendment"] = dict(goal=reply, ns=rig.clock(), after=value)
                elif kind == "query":
                    reply = deepcopy(receipts.get(value))
                    if fault == "wrong_id":
                        reply["command"]["operation_id"] = "unrelated"
                    if fault == "missing":
                        reply = None
                    queries.append(dict(pid=proc.pid, operation_id=value, reply=reply))
                elif kind == "inspect":
                    observation = rig.witness()
                    reply = deepcopy(observation)
                    if fault == "wrong_tray":
                        reply["contacts"] = [scene["initial"]]
                    checks.append(dict(pid=proc.pid, operation_id=value, observation=observation, reply=reply))
                elif kind == "done":
                    record["result"] = value
                    proc.join(10)
                    require(proc.exitcode == 0, "finish")
                    break
                else:
                    raise ValueError(kind)
                conn.send(reply)
        finally:
            conn.close()
            if proc.is_alive():
                proc.kill()
                proc.join(10)
            processes[-1]["exit_code"] = proc.exitcode
            proc.close()
        if "result" in record:
            break
    with Journal(db) as ledger:
        record["events"] = ledger.events(task)
        record["state"] = ledger.load(task)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    require(not args.output.exists(), "existing output")
    sys.path.insert(0, str(args.fixture / "lib"))
    import mujoco
    import numpy
    from .station import Station, assets, PANS

    doc = dict(schema=1, sources=version(), pans=PANS, assets=assets(args.fixture),
               mujoco=mujoco.__version__, numpy=numpy.__version__, trials=[])
    require(doc["mujoco"] == "3.17.0" and doc["numpy"] == "2.5.5", "versions")
    with TemporaryDirectory() as tmp:
        for scene in design():
            rig = Station(args.fixture, scene["mass"])
            try:
                result = episode(scene, rig, Path(tmp) / (scene["task"] + ".db"))
                doc["trials"].append(result)
                print(scene["task"], result["result"], flush=True)
            finally:
                rig.close()
    with args.output.open("xb") as file:
        raw = json.dumps(doc, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
        file.write(gzip.compress(raw, mtime=0))


if __name__ == "__main__":
    main()
