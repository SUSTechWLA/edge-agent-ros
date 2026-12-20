"""SDD-168. Verify the independent, archived recount and paired negative controls."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ARCHIVE = ROOT / "artifacts/verification/tro-challenge/independent.zip"
SUMMARY = ROOT / "docs/evidence/tro-challenge/summary.json"
ARCHIVE_HASH = "c1264380dc365f5a5b654f10da731961181e85b7fe108538012f1fa7ed7f22ff"
METHODS = ("trek", "history_replan", "queue_only", "cursor_only")
RECORDS = ("development-recount", "generated-recount", "first-challenge", "public-challenge")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def lf(data):
    return data.replace(b"\r\n", b"\n")


def panel(data, plan, generated):
    """Rebuild the aggregates from per-trial results and the Wiki 07 block design."""
    rows = data["rows"]
    n = 2304 if generated else 144
    require(not data["errors"] and data["checked"] == data["expected"] == len(rows) == n, "count")
    require(data["scenes"] == n // 16 and not data["fields_with_multiple_truths"], "scene count")
    blocks = defaultdict(dict)
    totals = defaultdict(Counter)
    seen = set()
    for line in plan:
        if generated and line["layout"] != "development-A":
            continue
        for graph in range(48 if generated else 1):
            prefix = f"G{graph:02d}-" if generated else ""
            trial = prefix + line["trial_id"]
            method = line["method"]
            require(trial in rows and trial not in seen, f"trial {trial}")
            seen.add(trial)
            row = rows[trial]
            require(row["priority_conflicts"] == len(row["conflict_cases"]), trial)
            require(row["strict_priority"] == (row["success"] and not row["priority_conflicts"]), trial)
            for label in ("all", method, line["task_family"] + "/" + method):
                totals[label].update({k: int(v) for k, v in row.items() if type(v) in (bool, int)})
                totals[label]["n"] += 1
            blocks[prefix + line["pair_id"]][method] = row
    require(seen == set(rows) and totals == data["totals"], "totals")
    contrasts = defaultdict(Counter)
    pairs = Counter()
    for block in blocks.values():
        require(set(block) == set(METHODS), "pair methods")
        for outcome in ("success", "strict_priority"):
            for method in METHODS[1:]:
                key = str(int(block["trek"][outcome])) + str(int(block[method][outcome]))
                contrasts[method + "_" + outcome][key] += 1
                if method == "history_replan":
                    pairs[outcome + "_" + key] += 1
    require(contrasts == data["by_method"] and pairs == data["pairs"], "contrasts")
    return dict(csv_sha256=data["csv_hash"], audited=n, discrepancies=len(data["errors"]),
                blocks=len(blocks), by_method={k: totals[k] for k in ("all", *METHODS)},
                paired_outcomes=contrasts)


def controls(inner, public, expected_ids):
    first = inner["cases"]
    second = public["cases"]
    keys = [tuple(r[:3]) for r in first]
    require(len(keys) == len(set(keys)) == 1600, "duplicate or missing controls")
    require(keys == [tuple(r[:3]) for r in second], "different controls")
    require({r[0] for r in first} == expected_ids, "unknown trial")
    transitions = Counter()
    for a, b in zip(first, second):
        if a[1] != "control":
            transitions[a[3] + "/" + b[3]] += 1
    result = dict(negatives=sum(transitions.values()), transitions=transitions)
    for label, data in (("audit", inner), ("scored", public)):
        positives = set()
        negatives = Counter()
        groups, names = defaultdict(Counter), defaultdict(Counter)
        for trial, group, name, status, reason in data["cases"]:
            require(status in ("pass", "reject", "exception"), status)
            if status == "exception":
                require(reason == "ValueError", "exception class")
            if group == "control":
                require(name == "original" and status == "pass", "original failed")
                positives.add(trial)
            else:
                negatives[status] += 1
            groups[group][status] += 1
            names[name][status] += 1
        require(positives == expected_ids and sum(negatives.values()) == 1564, "controls")
        require(groups == data["by_group"] and names == data["by_name"], "case aggregates")
        result[label] = dict(originals=len(positives), outcomes=negatives, by_group=groups)
    return result


def summarize(compare=None):
    """Read immutable files only. No code is executed from the archive."""
    require(sha256(ARCHIVE.read_bytes()).hexdigest() == ARCHIVE_HASH, "archive digest")
    sources = {}
    with ZipFile(ARCHIVE) as archive:
        for name in ("plan.md", "recount.py", "challenge.py", "check_public.py"):
            src = archive.read("protocol/" + name)
            require(lf(src) == lf((HERE / name).read_bytes()), name)
            sources[name] = sha256(src).hexdigest()
        docs = [json.loads(archive.read(name + ".json")) for name in RECORDS]
    if compare is not None:
        for name, original in zip(RECORDS, docs):
            fresh = json.loads((compare / (name + ".json")).read_bytes())
            # Historical scripts hashed their own raw bytes. Git can normalize line endings.
            for key, path in (("script", "recount.py"), ("protocol_hash", "challenge.py"),
                              ("public_check", "check_public.py")):
                if key in original:
                    require(fresh[key] == sha256((HERE / path).read_bytes()).hexdigest(), path)
                    fresh[key] = original[key]
            require(fresh == original, name)
    dev, generated, inner, public = docs
    plan_bytes = lf((HERE.parent / "tro_mission/plan.csv").read_bytes())
    plan = list(csv.DictReader(plan_bytes.decode("utf-8-sig").splitlines()))
    sources["plan.csv"] = sha256(plan_bytes).hexdigest()
    for data in (dev, generated):
        require(data["script"] == sources["recount.py"] and data["plan"] == sources["plan.csv"], "plan")
    for data in (inner, public):
        require(data["protocol_hash"] == sources["challenge.py"], "protocol")
        require(data["live_version"] == data["recorded_version"] == inner["live_version"], "world")
    require(public["public_check"] == sources["check_public.py"], "public protocol")
    require(public["live_public"] == public["recorded_public"], "public version")
    sources.update({"world.py": inner["live_version"], "run.py": public["live_public"]})
    ids = {r["trial_id"] for r in plan if r["method"] == "trek"}
    return dict(archive_sha256=ARCHIVE_HASH, original_sources=sources,
                development=panel(dev, plan, False), generated=panel(generated, plan, True),
                challenge=controls(inner, public, ids))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", type=Path, help="directory with four new JSON results")
    args = parser.parse_args()
    report = summarize(args.compare)
    require(report == json.loads(SUMMARY.read_bytes()), "published summary mismatch")
    for key in ("development", "generated"):
        counts = report[key]
        print(key, counts["audited"], "verified, successes",
              {m: counts["by_method"][m]["success"] for m in METHODS})
    print("paired negative controls (audit/scored)", dict(report["challenge"]["transitions"]))


if __name__ == "__main__":
    main()
