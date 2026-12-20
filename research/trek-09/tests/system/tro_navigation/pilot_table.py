"""Fill the original Wiki06 trial IDs using only the independently scored records."""
import argparse
import csv
import gzip
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from .pilot import PLAN
from .__main__ import encode
from .discovery import require


def table(folder):
    with PLAN.open(encoding="utf-8-sig") as stream:
        plan = list(csv.DictReader(stream))
    with gzip.open(folder/"main.jsonl.gz", "rb") as f:
        raw = {r["plan"]["trial"]:r for r in map(json.loads, f)}
    score = json.loads((folder/"summary.json").read_bytes())
    with gzip.open(folder/"post.jsonl.gz", "rb") as f:
        post = list(map(json.loads, f))
    require(sha256(encode([*raw.values(), *post])).hexdigest() == score["raw_sha256"], "changed_archive")
    rows = {r["trial"]: r for r in score["trials"][:96]}
    meta = json.loads((folder/"design.json").read_bytes())
    require(len(plan)==len(rows)==len(raw)==96 and set(rows)==set(raw), "incomplete_table")
    out = StringIO()
    writer = csv.DictWriter(out, fieldnames=list(plan[0]), lineterminator="\n")
    writer.writeheader()
    for trial in plan:
        key = trial["trial_id"]
        r, details = rows[key], raw[key]
        require(r["method"] == trial["method"] and r["pair"] == trial["pair_id"], "wrong_pair")
        if not any(item["pair"] == r["pair"] and item["complete"] for item in rows.values()):
            raise ValueError("no_feasibility_witness")
        trigger = []
        if details["trigger"]:
            trigger.append("accepted@"+str(details["trigger"]["frame"]))
        if details["restart"]:
            trigger.append("charge_effect@"+str(details["restart"]["frame"]))
        events = [v["event"] for v in details["records"]]
        edit = details["trigger"]
        stale = sum(record["cmd"]["revision"] != (
            edit["reply"]["revision"] if edit and i > edit["frame"] else 0)
            for i, record in enumerate(details["records"]))
        source = meta["sources"]
        trial.update(status="executed", condition_seed="deterministic", task_version=meta["schema"],
            scene_version=source["docs/evidence/sdd155/floors.json"],
            truth_version=source["tests/system/sdd161_world.py"], scorer_version=score["scorer_sha256"],
            method_version=source["tests/system/tro_navigation/pilot_worker.py"],
            observation_scope="observed_grid_and_local_doorways",
            planned_trigger=("first_move_accepted" if trial["instruction"]!="original" else "none")
                            +"/"+trial["restart"],
            order_text_ref="design.json#/instruction", truth_ref="tests/system/sdd161_world.py",
            feasible="yes", actual_trigger="/".join(trigger) or "none",
            log_ref="main.jsonl.gz#"+key, evidence_ref="summary.json#"+key,
            clock_ref="main.jsonl.gz#"+key+"/elapsed_us",
            outcome="signed" if r["complete"] else "not_signed", failure_reason="/".join(r["errors"]),
            stale_effects=stale, duplicate_effects=len(events)-len(set(events)),
            missing_entities=len(r["missing"]), unexpected_entities=len(r["extra"]),
            interventions=0, moves=r["moves"], duration_ms=f'{r["elapsed_us"]/1000:.3f}',
            compute_ref="design.json#/platform",
            missing_data_reason="No per-process CPU or energy telemetry")
        writer.writerow(trial)
    return out.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    path = args.folder/"completed-pilot.csv"
    result = table(args.folder)
    if args.save:
        with path.open("x", encoding="utf-8", newline="") as f:
            f.write(result)
    require(result == path.read_text(encoding="utf-8"), "changed_table")
    print("96 allocated trial IDs and outcomes checked", sha256(result.encode()).hexdigest())
