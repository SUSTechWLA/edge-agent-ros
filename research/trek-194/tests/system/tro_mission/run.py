"""Matched experiments. The four controllers see the same station API."""
from __future__ import annotations
import argparse
import csv
from copy import deepcopy
import gzip
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import platform
import random
from time import perf_counter_ns, process_time_ns

from navigation.open_floor import continuation as model
from .world import Station, truth, TEXT, EDITS, audit, wire, require, digest, NAV, SEARCH, INSPECT

ROOT = Path(__file__).resolve().parents[3]
PLAN = Path(__file__).with_name("plan.csv")
METHODS = ("trek","history_replan","queue_only","cursor_only")
CLOCK = "perf_counter_ns"
DEVELOPMENT = "7916fb75b6ba6ad2c95bb1c1c02bf897fbc66739a046db1c5df8bf1c2f0daf36"


def sources():
    paths = [*Path(__file__).parent.glob("*.py"),
             *(ROOT/"navigation/open_floor"/n for n in ("__init__.py","continuation.py","journal.py")),
             ROOT/"edge_contracts/open_floor.py",ROOT/"docs/evidence/sdd155/floors.json",
             ROOT/"tests/system/sdd155_world.py",PLAN]
    return {p.relative_to(ROOT).as_posix():sha256(p.read_bytes().replace(b"\r\n",b"\n")).hexdigest()
            for p in sorted(paths)}


def plan(split):
    require(sha256(PLAN.read_bytes().replace(b"\r\n",b"\n")).hexdigest() == DEVELOPMENT, "plan_drift")
    with PLAN.open(encoding="utf-8-sig",newline="") as f:
        design = list(csv.DictReader(f))
    require(len(design)==144 and len({r["trial_id"] for r in design})==144, "bad_plan")
    if split == "generated":
        grid = []
        for i in range(48):
            for cell in design:
                if cell["layout"] == "development-A":
                    grid.append(dict(cell,layout=f"generated-{i:02}",pair_id=f'G{i:02}-{cell["pair_id"]}',
                                     trial_id=f'G{i:02}-{cell["trial_id"]}',split=split))
        design = grid
    for key, rows in groupby(design,key=lambda r:r["pair_id"]):
        block = list(rows)
        require(sorted(r["method"] for r in block)==sorted(METHODS), "unpaired")
        seed = int(digest(["layout-v1",block[0]["layout"]])[:8],16)
        random.Random("blind-order-v1-"+key).shuffle(block)
        for i, r in enumerate(block):
            yield dict(r,seed=seed,run_order=i+1)


def apply(s, event):
    k, data = event
    if k == "start":
        return model.start(**data)
    if k == "edit":
        model.amend(s, **data)
    elif k == "intent":
        model.observe(s, data["view"])
        s.update(pending=data["command"], seq=s["seq"]+1, charging=data["charging"])
    elif k == "effect":
        model.settle(s, data)
    else:
        raise ValueError("unknown_event")
    return s


class Controller:
    """Faults reconstruct from a serialized checkpoint. Process kill is tested separately."""
    def __init__(self, method, task, text, site):
        self.method = method
        self.history, self.s, self.work, self.calls = [], None, 0, 0
        self.record("start",dict(task=task,trace=task+"-trace",binding="station-1",text=text,site=site))
        self.initial = deepcopy(self.s["rule"])
        self.queued = set()

    def record(self, name, data):
        self.s = apply(self.s, (name,data))
        if self.method == "history_replan":
            self.history.append((name,data))

    def step(self, view):
        self.calls += 1
        if self.method == "history_replan":
            rebuilt = None
            for event in self.history:
                rebuilt = apply(rebuilt,event)
            self.s = rebuilt
            self.work += len(self.history)
        def eligible(s):
            if self.method != "queue_only" or not s["revision"] or s["rule"]["family"] == "survey":
                return model.targets(s)
            old = model.targets(dict(s,rule=self.initial))
            return ([v for v in model.targets(s) if v["id"] in self.queued]
                    + [v for v in old if v["id"] not in self.queued])
        c = model.decide(self.s, view, eligible)
        if self.method == "history_replan" and "report" not in c:
            self.history.append(("intent",dict(view=view,command=c,charging=self.s["charging"])))
        return c

    def edit(self, text):
        self.queued.update(self.s["seen"])
        self.record("edit",dict(text=text,revision=self.s["revision"]))

    def restore(self):
        # Snapshot excludes the simulator and action results not yet acknowledged.
        saved = dict(method=self.method,state=deepcopy(self.s),initial=self.initial,queued=sorted(self.queued))
        if self.method == "cursor_only":
            saved["state"].pop("pending")
            saved["state"].pop("seq")
        if self.method == "history_replan":
            saved = dict(method=self.method,history=self.history)
        payload = wire(saved)
        decoded = json.loads(payload)
        if self.method == "history_replan":
            self.history, self.s = decoded["history"], None
            for event in self.history:
                self.s = apply(self.s, event)
            self.work += len(self.history)
        else:
            self.s, self.queued = decoded["state"],set(decoded["queued"])
            self.initial = decoded["initial"]
        return len(payload)


def trial(p):
    family, task = p["task_family"],p["trial_id"]
    world = truth(p["layout"],p["seed"],family)
    sim = Station(world,task)
    log = dict(p,edits=[],receipts=[],restart=None,halt="",report=None,text=TEXT[family],
               world_sha256=digest(world),observations=[],timing=[],queries=[],snapshot_bytes=0)
    start = perf_counter_ns()
    cpu = process_time_ns()
    ctrl = Controller(p["method"],task,log["text"],world["site"])
    try:
        for n in range(180):
            if perf_counter_ns()-start > 5_000_000_000:
                log["halt"] = "timeout"
                break
            view = sim.view()
            log["observations"].append(view)
            t = perf_counter_ns()
            c = ctrl.step(view)
            log["timing"].append(perf_counter_ns()-t)
            if "report" in c:
                log["report"] = c["report"]
                break
            sim.accept(c,len(log["edits"]))
            if n == 0 and p["intervention"] in ("edit","both"):
                log["accepted_ns"] = perf_counter_ns()-start
                for text in EDITS[family]:
                    ctrl.edit(text)
                    log["edits"].append(text)
                log["commit_ns"] = perf_counter_ns()-start
            receipt = sim.effect()
            log["receipts"].append(receipt)
            if n == 0 and p["intervention"] in ("interrupt","both"):
                log["snapshot_bytes"] = ctrl.restore()
                log["restart"] = "after_effect"
                if not ctrl.s.get("pending"):
                    log["observed_position"] = sim.view()["here"]
                    log["halt"] = "operation_unattributed"
                    break
                op = ctrl.s["pending"]["operation_id"]
                log["queries"].append(op)
                receipt = sim.query(op)
                require(receipt is not None, "unresolved")
            ctrl.record("effect",receipt)
        else:
            log["halt"] = "step_limit"
    except (ValueError,KeyError,TypeError) as exc:
        log["halt"] = type(exc).__name__+" "+str(exc)
    log.update(duration_ms=(perf_counter_ns()-start)/1e6, cpu_ms=(process_time_ns()-cpu)/1e6,
               replan_count=ctrl.calls, replayed_events=ctrl.work, model_calls=0,
               message_bytes=sum(len(wire(x)) for x in log["observations"]+log["receipts"]+
                                 [r["command"] for r in log["receipts"]]+log["edits"]+log["queries"]+
                                 [sim.query(op) for op in log["queries"]]+[log["text"],log["report"]]))
    return log


def scored(r):
    w = truth(r["layout"],r["seed"],r["task_family"])
    require(r["world_sha256"] == digest(w) and r["text"] == TEXT[r["task_family"]], "truth_changed")
    a = audit(r,w)
    out = {k:r[k] for k in ("trial_id","pair_id","split","task_family","layout","intervention","method",
                            "run_order","seed","duration_ms","cpu_ms","replan_count","replayed_events",
                            "snapshot_bytes","message_bytes","model_calls")}
    return dict(out,**a,status="observed",scene_version=w["site"],task_version="168-1",truth_version="168-1",
                scorer_version="168-1",method_version=model.VERSION,plugin_versions="continuation-"+model.VERSION,
                model_version="none",observation_scope="adjacent",time_budget_s=5,energy_budget="470/3200/30",
                compute_budget="180 intents",planned_trigger=r["intervention"],order_text_ref=r["text"],
                truth_ref=r["world_sha256"],feasible=True,actual_trigger=("edit" if r["edits"] else "")+
                ("+restart" if r["restart"] else "") or "none",log_ref=r["trial_id"]+".json.gz",
                evidence_ref=digest(r),clock_ref=CLOCK,outcome="pass" if a["success"] else "fail",
                interventions=0,cost=0,compute_ref="cpu_ms",missing_data_reason="",
                edit_us=(r.get("commit_ns",0)-r.get("accepted_ns",0))/1000,
                planning_us=sum(r["timing"])/1000,queries=len(r["queries"]))


def summary(rows):
    pairs = {}
    for row in rows:
        pairs.setdefault(row["pair_id"],{})[row["method"]] = row
    res = {}
    for m in METHODS:
        plane = [p[m] for p in pairs.values()]
        wins = sum(p["trek"]["success"] and not p[m]["success"] for p in pairs.values())
        losses = sum(p[m]["success"] and not p["trek"]["success"] for p in pairs.values())
        res[m]=dict(n=len(plane),trek_wins=wins,trek_losses=losses,
                    both_success=sum(p["trek"]["success"] and p[m]["success"] for p in pairs.values()),
                    both_fail=sum(not p["trek"]["success"] and not p[m]["success"] for p in pairs.values()),
                    **{k:sum(r[k] for r in plane) for k in ("success","stale_effects","duplicate_effects",
                       "queries","moves","charges","message_bytes","replayed_events","replan_count","snapshot_bytes")})
    return res


def run(dest,split,review):
    design = list(plan(split))
    manifest = dict(plan=digest(design),sources=sources(),python=platform.python_version(),split=split)
    if not review:
        dest.mkdir(parents=True,exist_ok=False)
        (dest/"manifest.json").write_bytes(wire(manifest))
    else:
        original = json.loads((dest/"manifest.json").read_bytes())
        require(original["plan"]==manifest["plan"] and original["sources"]==manifest["sources"], "protocol_drift")
    rows=[]
    for p in design:
        path = dest/(p["trial_id"]+".json.gz")
        if not review:
            path.write_bytes(gzip.compress(wire(trial(p)),mtime=0))
        r = json.loads(gzip.decompress(path.read_bytes()))
        require(all(r[k]==p[k] for k in p if p[k] != ""), "unmatched")
        rows.append(scored(r))
    require(manifest["sources"]==sources(),"source_drift")
    table = summary(rows)
    if review:
        with (dest/"results.csv").open(encoding="utf8",newline="") as f:
            require(list(csv.DictReader(f))==[{k:str(v) for k,v in row.items()} for row in rows],"table_drift")
        require(json.loads((dest/"summary.json").read_bytes())==table,"result_drift")
    else:
        with (dest/"results.csv").open("x",encoding="utf8",newline="") as f:
            writer = csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        (dest/"summary.json").write_text(json.dumps(table,indent=2)+"\n",encoding="utf8")
    print(json.dumps(table))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    parser.add_argument("--split",choices=["development","generated"],default="development")
    parser.add_argument("--review",action="store_true")
    args = parser.parse_args()
    run(args.directory,args.split,args.review)
