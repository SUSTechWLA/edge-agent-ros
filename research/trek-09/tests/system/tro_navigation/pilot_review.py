"""Independently score all Wiki06 trial IDs, including deliberate stops."""
import argparse
import csv
import gzip
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from tests.system.sdd161_world import START, World, audit_world
from tests.system.sdd161_audit import _reachable
from .pilot import EDITS, EXCLUDE, PRIORITY, ORDER, design, sources
from .__main__ import encode
from .discovery import require


def audit(plan, row):
    require(plan == row["plan"], "pair_mismatch")
    world = World(plan["scene"])
    truth = {d["entity_id"]: d for d in world.truth() if d["category"] == "会议室"}
    wanted = set(truth)
    edits = EDITS[plan["instruction"]]
    task = sha256(plan["trial"].encode()).hexdigest()[:20]
    require(row["task"] == task, "wrong_task")
    checked, free, seen = set(), set(), set()
    records, checks, priority = [], [], []
    trigger, restart = row["trigger"], row["restart"]
    revision = charges = moves = previous = 0
    first_inspection = first_charge = first_after_charge = None
    intervened = None
    for i, step in enumerate(row["records"]):
        view, cmd = world.observe(), step["cmd"]
        require(step["view_hash"] == sha256(encode(view)).hexdigest()[:24], "unmatched_view")
        require(previous <= step["accepted_us"] <= step["effect_us"], "bad_clock")
        previous = step["effect_us"]
        require(cmd["task_id"] == task and cmd["trace_id"] == "t-"+task
                and cmd["operation_id"] == f"{task}/floor/{i+1}" and cmd["revision"] == revision, "wrong_effect")
        receipt = world.execute(cmd)
        require(receipt["event_id"] == step["event"], "wrong_receipt")
        records.append(dict(observation=view, command=cmd, receipt=receipt))
        free.update((x, y) for x, y, v in view["cells"] if v == 0)
        seen.update(d["entity_id"] for d in view["doors"])
        if cmd["kind"] == "move":
            moves += 1
        elif cmd["kind"] == "inspect":
            key = cmd["entity_id"]
            require(key in truth and key in seen and key not in checked, "wrong_or_repeated_visit")
            if first_inspection is None:
                first_inspection = i
            if first_charge is not None and first_after_charge is None:
                first_after_charge = i
            if revision and PRIORITY in edits:
                connected = _reachable(tuple(view["pose"]), free)
                options = {k for k in (seen & wanted) - checked if tuple(truth[k]["point"]) in connected}
                west = {k for k in options if truth[k]["zone"] == "西区"}
                if west and options - west:
                    priority.append(dict(frame=i, chosen=key, west=sorted(west), other=sorted(options-west),
                                         correct=key in west))
            checked.add(key)
            checks.append(dict(truth[key], operation_id=cmd["operation_id"], frame=i+1,
                               event_id=receipt["event_id"]))
        else:
            charges += 1
            if first_charge is None:
                first_charge = i
                if plan["fault"]:
                    cursor = plan["method"] == "cursor_only"
                    restored = dict(frame=i, checked=sorted(checked), revision=revision,
                                    pending=None if cursor else cmd["operation_id"])
                    require(restart["frame"] == i and restart["code"] != 0 and restart["restored"] == restored
                            and step["effect_us"] <= restart["boot_us"], "wrong_checkpoint")
                    if cursor:
                        require(not row["queries"] and i == len(row["records"])-1
                                and row["status"] == "unresolved_charge", "unsafe_resumption")
                    else:
                        require(row["queries"] == [cmd["operation_id"]] and restart["event"] == receipt["event_id"]
                                and restart["settled_us"] >= restart["boot_us"], "wrong_reconciliation")
                        previous = restart["settled_us"]
        if edits and i == (0 if plan["trigger"] == "accepted" else first_inspection):
            require(intervened is None and trigger["frame"] == i, "trigger")
            if plan["trigger"] == "accepted":
                require(step["accepted_us"] <= trigger["at_us"] <= previous, "not_in_flight")
            else:
                require(trigger["at_us"] >= previous, "not_after_visit")
                previous = trigger["at_us"]
            intervened = sorted(checked)
            revision = len(edits)
            require(trigger["reply"] == dict(checked=intervened, revision=revision), "prefix_not_retained")
            if EXCLUDE in edits:
                wanted -= {k for k in wanted - checked if truth[k]["zone"] == "东区"}
    require(bool(trigger) == bool(edits) and (not edits or intervened is not None), "missed_edit")
    require(bool(restart) == (plan["fault"] and first_charge is not None), "wrong_fault_window")
    require(restart or not row["queries"], "extra_query")
    require(previous <= row["elapsed_us"] and len(records) <= 2048, "time_or_step_budget")
    errors = []
    if row["status"] == "RETURNED":
        audit_world(plan["scene"], records)
        review = sorted(d["entity_id"] for d in checks if d["outcome"] != "clear")
        report = dict(task_id=task, trace_id="t-"+task, map_id=view["map_id"], start=list(START),
                      returned=list(START), revision=revision, scope="reachable_observed", checks=checks,
                      review=review, excluded=sorted(set(truth)-wanted), charges=charges)
        if encode(report) != encode(row["report"]):
            errors.append("report")
    else:
        require(row["report"] is None, "early_report")
        errors.append(row["status"])
    if checked - wanted:
        errors.append("unexpected_inspection")
    if wanted - checked:
        errors.append("missing_inspection")
    if any(not choice["correct"] for choice in priority):
        errors.append("west_order")
    if row["elapsed_us"] > 120000000:
        errors.append("deadline")
    trajectory = [[r["cmd"]["kind"], r["cmd"]["point"], r["cmd"].get("entity_id")] for r in row["records"]]
    return dict(**plan, complete=not errors, errors=errors, checked=sorted(checked),
                missing=sorted(wanted-checked), extra=sorted(checked-wanted), priority=priority, moves=moves,
                charges=charges, checks_before_edit=intervened, first_charge=first_charge,
                first_inspection=first_inspection, first_after_charge=first_after_charge,
                restarted=bool(restart), reconciled=bool(row["queries"]), elapsed_us=row["elapsed_us"],
                trajectory_sha256=sha256(encode(trajectory)).hexdigest())


def summary(rows):
    regular, extra = rows[:96], rows[96:]
    methods = {}
    for name in ("trek", "history_replan", "queue_only", "cursor_only"):
        group = [r for r in regular if r["method"] == name]
        choices = [p for r in group for p in r["priority"]]
        methods[name] = dict(n=len(group), complete=sum(r["complete"] for r in group),
                             steady=sum(r["complete"] and not r["fault"] for r in group),
                             restart=sum(r["complete"] and r["fault"] for r in group),
                             triggered=sum(r["restarted"] for r in group),
                             recovered=sum(r["reconciled"] for r in group),
                             with_progress=sum(r["reconciled"] and r["first_after_charge"] is not None for r in group),
                             unexpected=sum(len(r["extra"]) for r in group),
                             choices=len(choices), correct=sum(p["correct"] for p in choices),
                             moves=sum(r["moves"] for r in group))
    pairs = []
    by_key = {(r["pair"], r["method"]):r for r in regular}
    for a, b in combinations(methods, 2):
        treated = [(r, by_key[r["pair"], b]) for r in regular if r["method"] == a]
        pairs.append(dict(a=a, b=b, both=sum(x["complete"] and y["complete"] for x,y in treated),
                          a_only=sum(x["complete"] and not y["complete"] for x,y in treated),
                          b_only=sum(y["complete"] and not x["complete"] for x,y in treated),
                          neither=sum(not x["complete"] and not y["complete"] for x,y in treated),
                          same_path=sum(x["trajectory_sha256"] == y["trajectory_sha256"] for x,y in treated)))
    return dict(methods=methods, pairs=pairs, post_complete=sum(r["complete"] for r in extra),
                post_n=len(extra), scorer_sha256=sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--publish", type=Path)
    args = parser.parse_args()
    source = args.folder
    protocol = (source/"design.json").read_bytes()
    meta = json.loads(protocol)
    require(meta["plan"] == design() and meta["instruction"] == ORDER and meta["edits"] == EDITS, "design_drift")
    if meta["sources"] != sources():
        print("Files differ from archived sources. Only recorded effects are reviewed.")
    rows = []
    raw = []
    if args.publish:
        hashes = json.loads((source/"hashes.json").read_bytes())
        require(len(hashes) == len(meta["plan"]), "trial_count")
        for plan in meta["plan"]:
            name = plan["trial"]+".json.gz"
            payload = (source/name).read_bytes()
            require(sha256(payload).hexdigest() == hashes[name], "archive_mismatch")
            raw.append(json.loads(gzip.decompress(payload)))
    else:
        for name in ("main", "post"):
            with gzip.open(source/(name+".jsonl.gz"), "rb") as f:
                raw.extend(json.loads(line) for line in f)
    require(len(raw) == len(meta["plan"]), "missing_data")
    for plan, row in zip(meta["plan"], raw):
        rows.append(audit(plan, row))
    summary_data = summary(rows)
    summary_data.update(design_sha256=sha256(protocol).hexdigest(),
                        raw_sha256=sha256(encode(raw)).hexdigest(), trials=rows)
    if args.publish:
        out = args.publish
        out.mkdir(parents=True, exist_ok=False)
        (out/"design.json").write_bytes(protocol)
        for name, group in (("main", raw[:96]), ("post", raw[96:])):
            (out/(name+".jsonl.gz")).write_bytes(gzip.compress(b"".join(encode(row)+b"\n" for row in group), mtime=0))
        (out/"summary.json").write_text(json.dumps(summary_data, indent=2), encoding="utf-8")
    else:
        require(encode(json.loads((source/"summary.json").read_bytes())) == encode(summary_data), "wrong_summary")
    print(json.dumps({k:v for k, v in summary_data.items() if k!="trials"}, indent=2))


if __name__ == "__main__":
    main()
