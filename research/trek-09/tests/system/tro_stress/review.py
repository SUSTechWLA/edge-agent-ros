"""SDD-172. Rebuild the station and time-varying obligations without running a controller."""
from argparse import ArgumentParser
from collections import Counter
import csv
import gzip
from hashlib import sha256
import io
from itertools import product
import json
from pathlib import Path
from random import Random

from tests.system.tro_mission.world import TEXT, EDITS, SEARCH, INSPECT, distances, digest, require, wire
from .run import design, fixture, sources, EXCLUDE, FAMILIES, SEEDS, LIMIT, TIMES, ARMS, DIRECTIONS


def score(p, row):
    world, affected, wrong, _ = fixture(p)
    family, timing, arm = p["family"], p["timing"], p["arm"]
    task = digest(p)[:20]
    require(p == row["plan"] and task == row["task"] and row["text"] == TEXT[family]
            and digest(world) == row["world_hash"] and row["affected"] == affected, "wrong_input")
    entities = {e["id"]:e for e in world["entities"]}
    excluded = {k for k, d in entities.items() if d["group"] == EXCLUDE[family]}
    back = distances(world["edges"])
    site = world["site"]
    index, energy, here = 0, 470, "0"
    visited, known, prefix, over, checked, events = set(), set(), set(), set(), {}, set()
    edits = row["amendment"]
    trigger_frame = None
    records = row["records"]
    require(len(records) <= LIMIT, "excess_budget")
    expected_action = "search" if family == SEARCH else "inspect"
    def verify_view(data):
        edges = world["edges"][here]
        visible = [dict(v) for v in entities.values() if v["node"] in (*edges, here)]
        known.update(v["id"] for v in visible)
        snapshot = dict(frame=index, site=site, here=here, edges=edges, energy=energy,
                        reserve=30, capacity=3200, entities=visible)
        canonical = digest(snapshot)
        for observation in visible:
            if observation["id"] == affected:
                observation["group"] = wrong
        local = digest(snapshot)
        require(data["local"] == local and data["used"] == (canonical if arm.endswith("_registry") else local),
                "wrong_observation")
    for i, r in enumerate(records):
        visited.add(here)
        verify_view(r)
        receipt = r["receipt"]
        c = receipt["command"]
        op = f"{task}/{i+1}"
        k, target, key = c["kind"], c["point"], c["entity"]
        rev = int(trigger_frame is not None)
        expected_cmd = dict(task_id=task, trace_id=task+"-trace", binding="station-1", revision=rev, site=site,
                            frame=i, origin=here, kind=k, point=target, entity=key, operation_id=op)
        require(wire(expected_cmd) == wire(c), "wrong_operation")
        if i == 0 and timing == "first_move":
            require(k == "move", "wrong_trigger")
            trigger_frame = i
        event = digest(c)
        require(event not in events, "duplicate_event")
        events.add(event)
        extra = {}
        if k == "move":
            require(key is None and target in world["edges"][here], "non_edge")
            energy -= world["edges"][here][target]
            here = target
        elif k == "charge":
            require(key is None and here == target == "0" and energy < 3200, "bad_charge")
            energy = 3200
            extra.update(contact=True, current_a=3)
        else:
            require(k == expected_action and key in known and key not in checked
                    and entities[key]["node"] == here == target, "bad_identity")
            value = key if family == SEARCH else world["outcomes"][key]
            extra["value"] = value
            checked[key] = dict(kind=k, operation_id=op, event_id=event, value=value,
                                review=(family == INSPECT and value != "clear"))
            if rev == 0:
                prefix.add(key)
            elif key in excluded:
                over.add(key)
        index += 1
        expected = dict(command=c, position=here, frame=index, energy=energy, status="applied",
                        event_id=event, stopped=True, **extra)
        require(energy >= 30+back[here] and wire(expected) == wire(receipt), "wrong_receipt")
        require(wire(r["ack"]) == wire(dict(frame=index, revision=int(trigger_frame is not None))), "bad_ack")
        if timing == "after_check" and trigger_frame is None and key in excluded:
            trigger_frame = index
    require(bool(edits) == (trigger_frame is not None), "wrong_trigger")
    if edits:
        expected_trigger_id = f"{task}/{max(trigger_frame, 1)}"
        expected_edit = dict(trigger=expected_trigger_id, text=EDITS[family][0], reply=dict(revision=1, frame=trigger_frame))
        require(wire(edits) == wire(expected_edit), "bad_edit")
    if row["report"] is not None:
        require(len(records) < LIMIT and not row["halt"], "budget")
        verify_view(row["final"])
    require(row["registry_reads"] == (len(known) if arm.endswith(("_registry", "_common")) else 0), "extra_data")
    expected_items = set(entities) if not edits else set(entities)-excluded
    missing = expected_items-set(checked)
    final_report = dict(items=checked, position=here, frame=len(records), site=site,
                        coordinate_frame="station", revision=int(bool(edits)))
    consistent = wire(row["report"]) == wire(final_report)
    complete = (consistent and not row["halt"] and here == "0" and visited == set(world["edges"])
                and bool(edits) == (timing != "unchanged"))
    if row["report"] is not None:
        require(row["commits"] == 2+2*len(records)+int(bool(edits)), "event_count")
    return dict(**p, trial=task, affected=affected or "", trigger_frame=trigger_frame,
                candidate=row["report"] is not None, truthful_report=consistent,
                affected_checked_prior=bool(edits and affected in prefix),
                previously_checked=len(prefix) if edits else 0, legitimate_excluded=len(prefix & excluded) if edits else 0,
                required=len(expected_items | prefix), checked=len(checked), missing=len(missing),
                unauthorized=len(over), accepted=bool(complete and not over and not missing),
                final_only=bool(complete and set(checked)==expected_items), halt=row["halt"] or "",
                registry_reads=row["registry_reads"], effects=len(records),
                path=digest([[r["receipt"]["command"][i] for i in ("kind","entity","point")] for r in records]))


def counts(rows):
    fields = ("candidate", "truthful_report", "accepted", "final_only", "affected_checked_prior",
              "missing", "unauthorized", "legitimate_excluded", "registry_reads", "effects")
    return dict(n=len(rows), **{name:sum(r[name] for r in rows) for name in fields})


def paired(index, direction, method, control):
    treatment = direction+"_"+method
    baseline = "clean" if control == "clean" else direction+"_"+control
    pairs = [(index[s,f,treatment],index[s,f,baseline]) for s in SEEDS for f in FAMILIES]
    diffs = [int(a["accepted"])-int(b["accepted"]) for a,b in pairs]
    cluster = [(a+b)/2 for a,b in zip(diffs[::2], diffs[1::2])]
    rng = Random(172030)
    dist = sorted(sum(rng.choices(cluster, k=len(cluster)))/len(cluster) for _ in range(10000))
    return dict(arm=treatment, control=baseline, gained=diffs.count(1), lost=diffs.count(-1),
                same_path=sum(a["path"] == b["path"] for a,b in pairs), difference=sum(diffs)/len(pairs),
                ci95=[dist[249],dist[9749]])


def summarize(rows):
    require(len(rows)==len(list(design())) and all(all(r[k]==v for k,v in p.items())
             for p,r in zip(design(),rows)), "unpaired")
    matrix = {t:{a:counts([r for r in rows if r["timing"]==t and r["arm"]==a])
                 for a in ARMS} for t in TIMES}
    late = {(r["seed"],r["family"],r["arm"]):r for r in rows if r["timing"]=="after_check"}
    comparisons = [paired(late, d, m, c) for d in DIRECTIONS
                   for m,c in (("local","clean"),("registry","local"),("common","local"))]
    return dict(n=len(rows), matrix=matrix, late_pairs=comparisons,
                by_family={f:{a:counts([r for r in late.values() if r["family"]==f and r["arm"]==a])
                              for a in ARMS} for f in FAMILIES},
                previously_checked={str(int(b)):{a:counts([r for r in late.values() if r["arm"]==a
                                          and r["affected_checked_prior"]==b]) for a in ARMS} for b in (True,False)})


def review(folder, publish=None):
    raw = (folder/"design.json").read_bytes().replace(b"\r\n", b"\n")
    meta = json.loads(raw)
    require(meta["plan"] == list(design()) and meta["limit"] == LIMIT, "changed_plan")
    hashes = json.loads((folder/"hashes.json").read_bytes())
    require(set(hashes)=={f"trials-{i:02}.jsonl.gz" for i in range(16)}, "missing_file")
    rows = []
    for i, name in enumerate(sorted(hashes)):
        packed = (folder/name).read_bytes()
        require(sha256(packed).hexdigest() == hashes[name], "archive_changed")
        batch = gzip.decompress(packed).splitlines()
        require(len(batch)==126, "missing_trial")
        for j,line in enumerate(batch):
            rows.append(score(meta["plan"][126*i+j], json.loads(line)))
    result = summarize(rows)
    result.update(reviewer=sha256(Path(__file__).read_bytes().replace(b"\r\n",b"\n")).hexdigest(),
                  design=sha256(raw).hexdigest(), archives=hashes)
    table = io.StringIO()
    writer = csv.DictWriter(table, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    if publish:
        require(sources()==meta["sources"], "source_drift")
        publish.mkdir(parents=True, exist_ok=False)
        (publish/"summary.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
        (publish/"outcomes.csv").write_bytes(table.getvalue().encode())
        (publish/"design.json").write_bytes(raw)
    return result, table.getvalue()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--publish", type=Path)
    group.add_argument("--check", type=Path)
    args = parser.parse_args()
    out, csv_table = review(args.folder, args.publish)
    if args.check:
        require(json.loads((args.check/"summary.json").read_bytes()) == out
                and (args.check/"outcomes.csv").read_text(encoding="utf-8") == csv_table, "summary_changed")
    print(out["n"], "cases checked")
    print(json.dumps(out["late_pairs"], indent=2))
