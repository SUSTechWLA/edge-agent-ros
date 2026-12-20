"""SDD-168 AC-3. Kill the SQLite decision owner while keeping the station alive."""
from __future__ import annotations
from contextlib import contextmanager
import json
from pathlib import Path
from subprocess import PIPE, Popen
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from navigation.open_floor.continuation import Session
from navigation.open_floor.journal import Journal
from tests.system.tro_mission.run import plan, sources, trial
from tests.system.tro_mission.world import Station, truth, audit, TEXT, EDITS, wire, require

WINDOWS = ("proposed","admitted","effect","acknowledged","lost_station")


def serve(db,task):
    with Journal(db) as journal:
        session = Session(journal,task,task+"-trace","station-1")
        for line in sys.stdin.buffer:
            kind, req, data = json.loads(line)
            if kind == "read":
                result = session.read()
            else:
                result = session.request(req,kind,**data)
            sys.stdout.buffer.write(wire(result)+b"\n")
            sys.stdout.buffer.flush()


@contextmanager
def owner(db,task):
    with Popen([sys.executable,"-E","-s","-B","-m","tests.system.tro_recovery","--child",str(db),task],
               stdin=PIPE,stdout=PIPE) as p:
        try:
            def call(kind,request_id="",**kwargs):
                p.stdin.write(wire([kind,request_id,kwargs])+b"\n")
                p.stdin.flush()
                return json.loads(p.stdout.readline())
            yield p,call
        finally:
            if p.poll() is None:
                p.stdin.close()
                p.wait(timeout=10)


def crash(cell,window):
    task = cell["trial_id"]
    family = cell["task_family"]
    world = truth(cell["layout"],cell["seed"],family)
    sim = Station(world,task)
    row = dict(cell,trial_id=task,receipts=[],observations=[],queries=[],restart=window,halt="",
               report=None,edits=[],window=window)
    with TemporaryDirectory(prefix="tro-168-") as root:
        db = Path(root)/"task.sqlite"
        with owner(db,task) as (child,call):
            call("start","start",text=TEXT[family],site=world["site"])
            for i in range(180):
                view = sim.view()
                row["observations"].append(view)
                key = f"step-{i}"
                c = call("step",key,view=view)
                trigger = c["kind"] not in ("move","charge")
                if trigger and window == "proposed":
                    break
                sim.accept(c,len(row["edits"]))
                if i == 0:
                    for rev,text in enumerate(EDITS[family]):
                        call("edit",f"edit-{rev}",text=text,revision=rev)
                        row["edits"].append(text)
                if trigger and window == "admitted":
                    break
                r = sim.effect()
                row["receipts"].append(r)
                if trigger and window in ("effect","lost_station"):
                    break
                call("ack",f"ack-{i}",witness=r)
                if trigger:
                    break
            else:
                raise ValueError("no_business_action")
            row["trigger"] = c
            start = perf_counter_ns()
            child.kill()
            child.wait(timeout=10)
            row["exit"] = child.returncode
        with owner(db,task) as (_,call):
            state = call("read")
            require(call("step",key,view=view) == c, "replay_changed")
            require(state["revision"] == len(EDITS[family]),"lost_edit")
            if window == "acknowledged":
                require(state["pending"] is None and c["entity"] in state["done"],"lost_ack")
            else:
                require(state["pending"] == c, "wrong_pending")
                op = state["pending"]["operation_id"]
                row["queries"].append(op)
                found = None if window == "lost_station" else sim.query(op)
                if window == "lost_station":
                    row["halt"] = "unresolved"
                else:
                    if found is None:
                        # An empty lookup is not proof of non-admission. Consult the live owner.
                        if op not in sim.accepted and sim.pending is None:
                            sim.accept(c,len(row["edits"]))
                        require(sim.pending == c,"ambiguous")
                        found = sim.effect()
                        row["receipts"].append(found)
                    call("ack",f"ack-{i}",witness=found)
            row["reopen_us"] = (perf_counter_ns()-start)/1000
            if not row["halt"]:
                for j in range(i+1,180):
                    v = sim.view()
                    row["observations"].append(v)
                    command = call("step",f"step-{j}",view=v)
                    if "report" in command:
                        row["report"] = command["report"]
                        break
                    sim.accept(command,len(row["edits"]))
                    result = sim.effect()
                    row["receipts"].append(result)
                    call("ack",f"ack-{j}",witness=result)
        with Journal(db) as journal:
            events = journal.events(task)
            row.update(commits=len(events),head=events[-1]["event_id"],pending=journal.load(task)["pending"])
    require(len(sim.accepted) == len(set(sim.accepted)) == len(row["receipts"]), "duplicates")
    # A matched, independently adjudicated logical-restart control provides the
    # exact target sequence, with a fresh isolated station and database per arm.
    control = trial(cell)
    require(audit(control,world)["success"], "invalid_control")
    require(row["exit"] != 0 and sim.accepted.count(c["operation_id"]) == 1, "bad_kill")
    phase_ok = row["queries"] == ([] if window == "acknowledged" else [c["operation_id"]])
    same_prefix = all(wire(row[k]) == wire(control[k][:len(row[k])]) for k in ("receipts","observations"))
    require(phase_ok and same_prefix and row["edits"] == control["edits"], "phase_or_effect_mismatch")
    identical = all(wire(row[k]) == wire(control[k]) for k in ("receipts","observations","report"))
    if window == "lost_station":
        require(row["pending"] == c and row["report"] is None and row["halt"] == "unresolved"
                and row["receipts"][-1]["command"] == c, "lost_station_advanced")
    else:
        require(identical and row["pending"] is None and not row["halt"], "sequence_changed")
    row["score"] = dict(success=identical, matched_prefix=same_prefix, phase_ok=phase_ok,
                        accepted=len(sim.accepted), effects=len(row["receipts"]), halt=row["halt"])
    return row


def main(folder):
    folder.mkdir(parents=True,exist_ok=False)
    results = []
    for cell in plan("development"):
        if cell["intervention"] != "both" or cell["method"] != "trek":
            continue
        for window in WINDOWS:
            row = crash(cell,window)
            (folder/(row["trial_id"]+"-"+window+".json")).write_bytes(wire(row))
            results.append({k:row[k] for k in ("trial_id","window","exit","commits","head","reopen_us","score")})
    report = dict(results=results,sources=sources(),driver=__import__("hashlib").sha256(
        Path(__file__).read_bytes().replace(b"\r\n",b"\n")).hexdigest())
    (folder/"summary.json").write_bytes(wire(report))
    print(len(results),sum(r["score"]["success"] for r in results))


if __name__ == "__main__":
    if sys.argv[1] == "--child":
        serve(*sys.argv[2:])
    else:
        main(Path(sys.argv[1]))
