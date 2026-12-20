"""Independent SDD-168 negative controls. Read-only panels; no publication or motion."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import argparse, csv, gzip, hashlib, json, sys

sys.path.insert(0, str(Path.cwd()))
from tests.system.tro_mission.world import audit, truth

DIR = Path(__file__).resolve().parent


def code(data):
    return hashlib.sha256(data).hexdigest()


def challenge(original):
    def change(section, name, fn):
        x = deepcopy(original)
        fn(x)
        if x == original:
            raise ValueError(f"ineffective change: {name}")
        return section, name, x

    def keyed(section, name, path, value):
        def put(x):
            for step in path[:-1]:
                x = x[step]
            x[path[-1]] = value
        return change(section, name, put)

    def swap(x, a, b):
        x[a], x[b] = x[b], x[a]

    yield change("receipt", "drop", lambda x: x["receipts"].pop(0))
    yield change("receipt", "duplicate", lambda x: x["receipts"].append(deepcopy(x["receipts"][0])))
    yield change("receipt", "swap", lambda x: swap(x["receipts"], 0, 1))
    for attr, val in dict(task_id="other", trace_id="other-trace", binding="station-2", revision=100,
                          origin="elsewhere", point="elsewhere", operation_id="other/91", site="alien").items():
        yield keyed("receipt", "command_"+attr, ["receipts",1,"command",attr], val)
    for attr, val in dict(stopped=False, frame=999, energy=0, position="elsewhere",
                          event_id=original["receipts"][0]["event_id"], status="unknown").items():
        yield keyed("receipt", "effect_"+attr, ["receipts",1,attr], val)
    yield change("observation", "swap", lambda x: swap(x["observations"], 0, 1))
    yield change("observation", "drop_last", lambda x: x["observations"].pop())
    for attr, val in dict(here="elsewhere", frame=999, energy=0, site="alien", edges={}).items():
        yield keyed("observation", "sample_"+attr, ["observations",1,attr], val)
    first, second = list(original["report"]["items"])[:2]
    yield change("report", "swap_items", lambda x: swap(x["report"]["items"], first, second))
    yield change("report", "missing", lambda x: x["report"]["items"].pop(first))
    item = original["report"]["items"][first]
    for attr, val in dict(event_id="0"*64, operation_id="other/2", review=not item["review"],
                          kind="other", value="fictitious").items():
        yield keyed("report", "item_"+attr, ["report","items",first,attr], val)
    for attr, val in dict(position="elsewhere", frame=999, revision=100, coordinate_frame="other",
                          site="alien").items():
        yield keyed("report", "final_"+attr, ["report",attr], val)

    def swap_events(x):
        led = x["report"]["items"]
        event1, event2 = led[first]["event_id"], led[second]["event_id"]
        led[first]["event_id"], led[second]["event_id"] = event2, event1
        for r in x["receipts"]:
            r["event_id"] = {event1:event2, event2:event1}.get(r["event_id"], r["event_id"])

    # Unlike simply swapping report items, this changes event names consistently.
    # With no external immutable source, this is diagnostic, not a wrong delivery.
    yield change("provenance", "consistent_event_swap", swap_events)
    yield keyed("provenance", "world_digest", ["world_sha256"], "0"*64)
    yield keyed("instruction", "different_order", ["text"], "停止巡检，只汇报位置。")
    if original["edits"]:
        yield keyed("instruction", "different_edit", ["edits",0], "保持原任务，不要变更。")
    if original["queries"]:
        yield keyed("recovery", "lost_query", ["queries"], [])
        yield keyed("recovery", "unrelated_query", ["queries",0], "other/1")
        yield keyed("recovery", "missing_restart", ["restart"], None)
    for i, r in enumerate(original["receipts"]):
        kind = r["command"]["kind"]
        if kind == "charge":
            yield keyed("effect", "no_contact", ["receipts",i,"contact"], False)
            yield keyed("effect", "zero_current", ["receipts",i,"current_a"], 0)
            break
    for i, r in enumerate(original["receipts"]):
        kind, entity = r["command"]["kind"], r["command"]["entity"]
        if kind in ("map","inspect","search"):
            if kind == "map":
                v = deepcopy(r["value"])
                v["cells"] = v["cells"][:-1]
            elif kind == "inspect":
                v = "occupied" if r["value"] == "clear" else "clear"
            else:
                v = "other_target"

            def wrong(x):
                p = x["report"]["items"][entity]
                x["receipts"][i]["value"] = p["value"] = v
                if kind == "inspect":
                    p["review"] = v != "clear"
            yield change("effect", "consistent_false_"+kind, wrong)
            break


def verdict(row, world):
    try:
        status = audit(row, world)
        return "pass" if status["success"] else "reject", status.get("failure_reason", "")
    except Exception as exc:
        return "exception", type(exc).__name__


def run(directory):
    doc = json.loads((directory/"manifest.json").read_bytes())
    version = "tests/system/tro_mission/world.py"
    result = dict(protocol_hash=code(Path(__file__).read_bytes()),
                  recorded_version=doc["sources"][version], live_version=code(Path(version).read_bytes()),
                  cases=[], by_name={}, by_group={})
    for file in sorted(directory.glob("*.json.gz")):
        src = json.loads(gzip.decompress(file.read_bytes()))
        if src["method"] != "trek":
            continue
        world = truth(src["layout"], src["seed"], src["task_family"])
        original = verdict(deepcopy(src), world)
        rows = [("control","original",*original)]
        if original[0] == "pass":
            rows.extend((g,n,*verdict(trial,world)) for g,n,trial in challenge(src))
        for group, name, status, reason in rows:
            result["by_name"].setdefault(name, Counter())[status] += 1
            result["by_group"].setdefault(group, Counter())[status] += 1
            result["cases"].append([src["trial_id"], group, name, status, reason])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source",type=Path)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    result = run(args.source)
    with args.output.open("x",encoding="utf8") as out:
        json.dump(result,out,ensure_ascii=False,sort_keys=True,indent=1)
    print(result["live_version"], result["recorded_version"])
    print(result["by_group"])
    print({k:v for k,v in result["by_name"].items() if v.get("pass") or v.get("exception")})
