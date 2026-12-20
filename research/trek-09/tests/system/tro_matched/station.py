"""The station lives outside each short-lived controller interpreter."""
from itertools import product
import multiprocessing
import random

from tests.system.tro_mission.world import (NAV, SEARCH, INSPECT, Station, audit, truth, TEXT, EDITS,
                                            digest, require)
from tests.system.tro_rua.component import METHODS, CRASH, read
from .controller import worker

CASES = ("plain", "edit", "lost", "both", "index", "stable", "offline", "saved")
TASKS = (NAV, SEARCH, INSPECT)
LAYOUTS = ("development-A", "development-C")


def design(pilot=False):
    rows = []
    for label, family, case in product(LAYOUTS, TASKS, CASES):
        if pilot and (label != LAYOUTS[0] or family != NAV or case not in ("edit", "both", "saved")):
            continue
        methods = list(METHODS)
        pair = f"M{label[-1]}-{TASKS.index(family)}-{case}"
        random.Random("171-"+pair).shuffle(methods)
        for order, method in enumerate(methods):
            intervention = {"plain": "none", "edit": "edit", "lost": "interrupt"}.get(case, "both")
            rows.append(dict(layout=label, seed=int(digest(["layout-v1", label])[:8], 16),
                             trial_id=pair, method=method, case=case, order=order,
                             task_family=family, intervention=intervention))
    return rows


def serve(row, station, method, payload, resume):
    n = len(row["receipts"])
    family, case = row["task_family"], row["case"]
    if method == "view":
        obs = station.view()
        row["observations"].append(obs)
        return obs
    if method == "accept":
        cmd = payload["command"]
        station.accept(cmd, len(row["edits"]))
        if n == 0 and row["intervention"] in ("edit", "both"):
            row["edits"].extend(EDITS[family])
        return row["edits"] if not n else []
    if method == "effect":
        require(payload["revision"] == len(row["edits"]), "bad revision at effect")
        row["receipts"].append(station.effect())
        return n == 0 and case not in ("plain", "edit", "saved")
    if method in ("poll", "lookup"):
        event = next(e for e in reversed(row["events"]) if e["kind"] == "accept")
        require(payload["ticket"] == event["ticket"], "wrong receipt ticket")
        op = event["command"]["operation_id"]
        if method == "lookup":
            require(resume, "unplanned recovery")
            row["queries"].append(op)
            if case == "offline":
                return None
        return station.query(op)
    if method not in ("confirmed", "recovery", "returned"):
        raise ValueError("unknown IPC request")
    return None


def run_phase(row, station, src, work, resume):
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe()
    proc = ctx.Process(target=worker, args=(sender, work, src, row["method"], row["case"],
                       row["trial_id"], row["text"], station.world["site"], resume))
    proc.start()
    sender.close()
    done = False
    try:
        while receiver.poll(45):
            try:
                method, payload = receiver.recv()
            except (EOFError, ConnectionResetError, BrokenPipeError):
                break
            if method == "finish":
                row.update(payload)
                done = True
                break
            event = dict(kind=method, resume=resume, **payload)
            row["events"].append(event)
            result = serve(row, station, method, payload, resume)
            if method in ("lookup", "poll", "view"):
                event["response"] = digest(result)
            receiver.send(result)
        proc.join(5)
        require(not proc.is_alive(), "worker timeout")
        row["exits"].append(proc.exitcode)
        require(done and proc.exitcode == 0 or not done and proc.exitcode == CRASH and not resume,
                f"unexpected exit {proc.exitcode}")
        return done
    finally:
        receiver.close()
        if proc.is_alive():
            proc.terminate()
            proc.join(5)
        proc.close()


def trial(spec, src, home):
    work = home/(spec["trial_id"]+"-"+spec["method"])
    work.mkdir()
    world = truth(spec["layout"], spec["seed"], spec["task_family"])
    station = Station(world, spec["trial_id"])
    row = dict(spec, edits=[], receipts=[], queries=[], observations=[], events=[], exits=[],
               text=TEXT[spec["task_family"]], restart=None, world_sha256=digest(world))
    if not run_phase(row, station, src, work, False):
        row["restart"] = "after_effect"
        run_phase(row, station, src, work, True)
    row["checkpoint"] = read(work/"order.json")
    row["index"] = read(work/"index-0.json") if (work/"index-0.json").exists() else None
    row["audit"] = audit(row, world)
    return row
