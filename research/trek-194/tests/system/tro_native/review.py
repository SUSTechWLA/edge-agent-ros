"""Offline event and paired-score audit, with no model or external dependency."""
import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from .driver import reminder, usable
from .run import COMMIT, IMAGE, METHODS, save, sources
from .site import (BUDGET, KEYS, MODEL, SECONDS, TOKENS, VERSION, WEIGHT, WINDOW, Site, audit,
                   compact, design, digest, require, trek)
from .workflow import FAMILIES, own_sha, question

ALL = (*METHODS, "phy_workflow", "phy_bound")


def check_calls(row):
    calls = row["calls"]
    require(0 < len(calls) <= BUDGET, "model budget")
    if any(not usable(c) for c in calls):
        require(row["halt"] == "model_receipt" and not row["score"]["success"], "invalid response")
    method = row["method"]
    wf = method in ("phy_workflow", "phy_bound")
    proposed, direct = [], []
    malformed = 0
    for i, call in enumerate(calls, 1):
        if not usable(call):
            require(call["finish"] == "error" and not call.get("tools"), "unusable tool")
            continue
        for tool in call["tools"]:
            args = tool["arguments"]
            require(tool["name"] == ("execute_order" if wf else "station"), "tool permission")
            if wf:
                bound = method == "phy_bound"
                if (bound and args) or (not bound and
                        (set(args) != {"family"} or args["family"] not in FAMILIES.values())):
                    malformed += 1
                    continue
                accepted = (not proposed and (bound or args["family"] == FAMILIES[row["task_family"]]))
                proposed.append(dict(call=i, family=args.get("family"), accepted=accepted))
            else:
                require(set(args) == {"action", "target"} and args["action"] in KEYS, "atomic schema")
                direct.append((i, args))
    if wf:
        require(row["proposals"] == proposed, "proposals")
        accepted = [p["call"] for p in proposed if p["accepted"]]
        require(accepted == sorted({s["call"] for s in row["stages"]}), "workflow invocation")
    else:
        require(direct == [(s["call"], s["arguments"]) for s in row["stages"]], "tool dispatch")
    phases = [s["phase"] for s in row["stages"]]
    expected = "executing" if not phases else "failed" if "failed" in phases else "succeeded"
    require(row["native"]["statuses"] == phases and row["native"]["task"] == expected, "native status")
    return malformed


def inspect(row, spec, method):
    require(all(row[k] == v for k, v in spec.items()) and row["method"] == method, "design")
    require(len(row["attempts"]) <= BUDGET and 0 <= row["elapsed"] <= SECONDS, "budget")
    site = Site(spec)
    native = method != "trek"
    prompts = {}
    if native:
        malformed = check_calls(row)
        require(len(row["stages"]) == len(row["attempts"]), "stage count")
        turns = row["turns"]
        require(1 <= len(turns) <= (9 if method == "phy_reminded" else 1), "turn count")
        first = question(site, method == "phy_bound") if method in ("phy_workflow", "phy_bound") else (
            spec["text"]+" 观测 "+compact(site.message()) if spec["probe"] else site.prompt())
        require(turns[0] == dict(first_call=1, prompt=first), "order")
        for turn in turns[1:]:
            offset = sum(s["call"] < turn["first_call"] for s in row["stages"])
            prompts.setdefault(offset, []).append(turn["prompt"])
    else:
        malformed = 0
        baseline = trek(spec)
        require(all(row[k] == v for k, v in baseline.items() if k != "elapsed"), "deterministic replay")
    for i in range(len(row["attempts"])+1):
        require(all(p == reminder(site) for p in prompts.get(i, [])), "feedback")
        if i == len(row["attempts"]):
            break
        step = row["attempts"][i]
        args = {k: step[k] for k in ("action", "target")}
        reply = site.step(**args)
        if native:
            stage = row["stages"][i]
            require(stage["arguments"] == args and stage["response"] == digest(reply) and
                    stage["handle"] == f"action-{i+1}" and
                    stage["phase"] == ("failed" if reply["result"] == "denied" else "succeeded"), "stage")
    require(all(compact(row[k]) == compact(v) for k, v in site.row.items() if k != "halt"), "station trace")
    require((row["halt"] == "") == (row["report"] is not None), "halt")
    require(row["score"] == audit(row, site.robot.world), "audit")
    # Counterfactual score without imposing the report tool. Never substitute this into the primary score.
    report = dict(items=site.items, position=site.robot.here, frame=site.robot.frame, site=site.robot.world["site"],
                  coordinate_frame="station", revision=len(row["edits"]))
    physical = audit(dict(row, report=report, halt=""), site.robot.world)
    return dict(trial_id=row["trial_id"], method=method, success=row["score"]["success"],
                duties=physical["success"], submissions=int(row["report"] is not None),
                calls=len(row.get("calls", [])), attempts=len(row["attempts"]), effects=len(row["receipts"]),
                denials=sum(a["result"] == "denied" for a in row["attempts"]),
                charges=physical["charges"], duplicates=physical["duplicate_effects"], stale=physical["stale_effects"],
                edits=int(bool(row["edits"])), malformed=malformed,
                invalid_model=sum(not usable(c) for c in row.get("calls", [])),
                native=row.get("native", {}).get("task"), halt=row["halt"],
                trajectory=digest([row["observations"], row["receipts"], row["report"]]))


def files(folder):
    names = ("records.json.gz", "family.json.gz", "bound.json.gz")
    raw = [(folder/n).read_bytes() for n in names]
    hashes = {name: sha256(b).hexdigest() for name, b in zip(names, raw)}
    first, family, bound = [json.loads(gzip.decompress(b)) for b in raw]
    meta = first["meta"]
    require(meta["sources"] == sources() and meta["upstream"] == COMMIT and meta["version"] == VERSION
            and meta["image"] == IMAGE and meta["model"]["model"] == MODEL and meta["model"]["digest"] == WEIGHT,
            "version")
    require(meta["design"] == design() and meta["methods"] == list(METHODS)
            and (meta["actions"], meta["calls"], meta["seconds"], meta["output"], meta["context"], meta["temperature"])
            == (BUDGET, BUDGET, SECONDS, TOKENS, WINDOW, 0), "settings")
    for extra in (family, bound):
        require(extra["primary"] == hashes[names[0]] and extra["workflow"] == own_sha(), "source")
    return hashes, first["probe"], first["records"] + family["records"] + bound["records"]


def review(folder):
    hashes, probe, records = files(folder)
    positive = inspect(probe, design(True)[0], "phy")
    require(positive["effects"] == 1 and probe["receipts"][0]["position"] == "1"
            and positive["native"] == "succeeded", "probe")
    plan = [(m, s) for m in ALL for s in design()]
    require(len(plan) == len(records), "inventory")
    scores = [inspect(row, spec, method) for row, (method, spec) in zip(records, plan)]
    ref = {r["trial_id"]: r["trajectory"] for r in scores if r["method"] == "trek"}
    totals = {}
    for method in ALL:
        part = [r for r in scores if r["method"] == method]
        totals[method] = dict(orders=len(part), **{k: sum(r[k] for r in part) for k in
            ("success", "duties", "submissions", "calls", "attempts", "effects", "denials", "charges",
             "duplicates", "stale", "edits", "malformed", "invalid_model")},
            identical=sum(r["trajectory"] == ref[r["trial_id"]] for r in part),
            native=dict(Counter(r["native"] or "na" for r in part)))
    return dict(sha256=hashes, probe=positive, summary=totals, scores=scores)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--out", type=Path)
    args = cli.parse_args()
    report = review(args.folder)
    if args.out:
        save(args.out, report)
    for key, item in report["summary"].items():
        print(key, item)
