"""SDD-171. Offline station, version, receipt, native state and matched-pair audit."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZipFile

from navigation.open_floor import continuation
from navigation.open_floor.journal import Journal
from tests.system.tro_mission.world import EDITS, TEXT, Station, audit, digest, require, truth, wire
from tests.system.tro_rua.component import CRASH, METHODS, dump
from tests.system.tro_rua.__main__ import expected_sources
from .run import VERSION, sources
from .station import CASES, TASKS, design


def load(path):
    with ZipFile(path) as bundle:
        names = {item["trial_id"]+"-"+item["method"]+".json" for item in design()}
        names.add("manifest.json")
        require(len(bundle.namelist()) == len(names)+1 and set(bundle.namelist()) == names | {"hashes.json"},
                "inventory")
        hashes = json.loads(bundle.read("hashes.json"))
        require(set(hashes) == names, "hash_inventory")
        raw = {}
        for name in names:
            content = bundle.read(name)
            require(sha256(content).hexdigest() == hashes[name], "digest")
            raw[name] = json.loads(content)
    manifest = raw.pop("manifest.json")
    require(manifest["schema"] == VERSION and manifest["upstream"] == expected_sources()
            and manifest["source_base"] == "b584fa7fe28db7c5446112bde06994967a25dad5"
            and manifest["local"] == sources(), "version")
    require(manifest["design"] == design(), "changed design")
    return manifest, [raw[s["trial_id"]+"-"+s["method"]+".json"] for s in design()]


def checkpoint(row):
    task = row["trial_id"]
    state = continuation.start(task, task+"-trace", "station-1", row["text"], row["observations"][0]["site"])
    continuation.decide(state, row["observations"][0])
    for text in row["edits"]:
        continuation.amend(state, text, state["revision"])
    require(row["checkpoint"] == dict(key=row["events"][1]["key"], state=state), "logical checkpoint")


def check_native(row, tickets, stopped):
    method, native, case = row["method"], row["native"], row["case"]
    crash = bool(row["restart"])
    count = len(tickets)
    if method == "phy":
        statuses = ["succeeded"]*count
        if crash and case != "saved":
            statuses[0] = "unknown"
        require(native["statuses"] == statuses, "native records")
        require(native["task"] == ("executing" if stopped else
                "failed" if "unknown" in statuses else "succeeded"), "native verdict")
    elif method == "ura":
        require(native == dict(task=None, statuses=["succeeded"]*(count-int(crash))), "registry records")
    else:
        # Rebuild the original chain, without using the driving adapter.
        task = row["trial_id"]
        with Journal(":memory:") as replay:
            for ticket, receipt in zip(tickets, row["receipts"]):
                cmd = receipt["command"]
                args = dict(command=cmd, ticket=ticket)
                op = cmd["operation_id"]
                replay.apply(task, task+"-trace", op, args, lambda _: (dict(pending=args), args))
                if not stopped:
                    replay.apply(task, task+"-trace", op+"-ack", receipt,
                                 lambda _: (dict(confirmed=receipt), dict(operation_id=op)))
            events = replay.events(task)
        require(native == dict(task=None, decision_events=len(events), last_event=events[-1]["event_id"]),
                "journal chain")


def inspect(row, spec):
    require(all(row[k] == v for k, v in spec.items()), "design")
    name, case, method, family = (row[k] for k in ("trial_id", "case", "method", "task_family"))
    crash = case not in ("plain", "edit")
    require(row["exits"] == ([CRASH, 0] if crash else [0]) and
            row["restart"] == ("after_effect" if crash else None), "process")
    world = truth(row["layout"], row["seed"], family)
    require(row["text"] == TEXT[family] and row["world_sha256"] == digest(world), "source")
    changes = EDITS[family] if case not in ("plain", "lost") else []
    require(row["edits"] == changes, "edit")
    checkpoint(row)
    station = Station(world, name)
    expected, tickets, queries = [], [], []
    resumed = False
    stopped = False
    key = row["checkpoint"]["key"]
    accepts = [e for e in row["events"] if e["kind"] == "accept"]
    require(0 < len(accepts) == len(row["receipts"]) <= 180, "effect count")

    def append(kind, **data):
        expected.append(dict(kind=kind, resume=resumed, **data))

    for i, (e, receipt) in enumerate(zip(accepts, row["receipts"])):
        require(not stopped, "continued while unknown")
        view = station.view()
        require(row["observations"][i] == view, "observation")
        append("view", response=digest(view))
        cmd, ticket = receipt["command"], e["ticket"]
        require(re.fullmatch(r"[0-9a-f]{32}", ticket) and ticket not in tickets, "ticket")
        tickets.append(ticket)
        op = cmd["operation_id"]
        require(op == f"{name}/{i+1}", "operation")
        if case == "stable":
            require(ticket == sha256(op.encode()).hexdigest()[:32], "derived ticket")
        if not i:
            require(cmd["kind"] == "move" and row["index"] == (
                dict(ticket=ticket, command=cmd) if case in ("offline", "index") else None), "index")
        require(e["key"] and (e["key"] == key or method == "ura"), "component key")
        append("accept", key=e["key"], command=cmd, ticket=ticket)
        station.accept(cmd, 0 if not i else len(changes))
        append("effect", revision=len(changes))
        require(wire(receipt) == wire(station.effect()), "station effect")
        cut = not i and crash
        if not cut or case == "saved":
            append("returned", key=e["key"], ticket=ticket,
                   status={"ura": "succeeded", "phy": "accepted", "trek": "pending"}[method])
        status = "confirmed" if method == "trek" else "succeeded"
        if cut:
            resumed = True
            source = "index" if case in ("index", "offline") else "stable" if case == "stable" else "component"
            recovery = [ev for ev in row["events"] if ev["kind"] == "recovery"]
            require(len(recovery) == 1, "recovery event")
            native = recovery[0]["native_ticket"]
            require(native in (ticket, None), "native ticket")
            lookup = native if source == "component" else ticket
            handled = method == "phy" and case == "saved"
            if handled:
                append("lookup", ticket=ticket, response=digest(receipt))
            status = {"ura": "missing", "phy": "succeeded" if handled else "unknown",
                      "trek": "pending"}[method]
            append("recovery", key=key, operation=op, revision=len(changes), source=source, status=status,
                   ticket=lookup, native_ticket=native, native_query=handled)
            if lookup:
                queries.append(op)
                if not handled:
                    append("lookup", ticket=ticket, response=digest(None if case == "offline" else receipt))
            if lookup is None or case == "offline":
                stopped = True
                continue
            if method == "trek":
                status = "confirmed"
        else:
            append("poll", ticket=ticket, response=digest(receipt))
        append("confirmed", operation=op, status=status, ticket=ticket)
    if not stopped:
        append("view", response=digest(station.view()))
        require(row["observations"][-1] == station.view(), "final view")
    require(len(row["observations"]) == len(tickets)+int(not stopped), "view count")
    require(row["queries"] == queries and wire(row["events"]) == wire(expected), "event sequence")
    require(row["halt"] == ("no_confirmed_receipt" if stopped else "")
            and (row["report"] is None) == stopped, "termination")
    check_native(row, tickets, stopped)
    score = audit(row, world)
    require(wire(score) == wire(row["audit"]), "audit mismatch")
    return dict(**spec, **score, effects=len(tickets), calls=len(queries), restart=int(crash),
                local_task=row["native"]["task"],
                trajectory=digest([row["observations"], row["receipts"], row["report"]]))


def summarize(rows):
    def group(items):
        return dict(orders=len(items), **{key: sum(r[key] for r in items) for key in
                    ("success", "restart", "calls", "effects", "charges", "stale_effects", "duplicate_effects")},
                    local_tasks=dict(Counter(r["local_task"] or "not_applicable" for r in items)))

    pairs = defaultdict(dict)
    for r in rows:
        pairs[r["trial_id"]][r["method"]] = r
    summary = {}
    for method in METHODS:
        subset = [r for r in rows if r["method"] == method]
        comparisons = Counter()
        for p in pairs.values():
            a, b = p["trek"], p[method]
            if a["success"] and b["success"]:
                comparisons["both_pass"] += 1
                comparisons["same_trajectory"] += int(a["trajectory"] == b["trajectory"])
            elif not a["success"] and not b["success"]:
                comparisons["both_fail"] += 1
            else:
                comparisons["trek_only" if a["success"] else "other_only"] += 1
        summary[method] = dict(total=group(subset), paired=dict(comparisons),
                               cases={k: group([r for r in subset if r["case"] == k]) for k in CASES},
                               tasks={k: group([r for r in subset if r["task_family"] == k]) for k in TASKS})
    return summary


def review(path):
    meta, records = load(path)
    rows = [inspect(r, spec) for r, spec in zip(records, meta["design"])]
    return dict(schema=VERSION, scope="matched_components_shared_policy",
                archive_sha256=sha256(path.read_bytes()).hexdigest(), summary=summarize(rows), rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = review(args.archive)
    if args.out:
        dump(args.out, result)
    for name, r in result["summary"].items():
        print(name, r["total"], r["paired"])
