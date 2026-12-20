"""Read-only independent reconstruction using station receipts, state and contact samples."""
from collections import Counter
import gzip
from hashlib import sha256
from itertools import product
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "artifacts/verification/tro-custody/main.json.gz"
SUMMARY = ROOT / "docs/evidence/tro-custody/summary.json"
STAGES = ("reach", "grasp", "lift", "align", "lower", "release", "retreat")


METHODS = ("trek", "history", "fixed", "cursor")
GOALS = {"drop": "other", "other": "drop"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def packed(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(obj):
    return sha256(packed(obj).encode()).hexdigest()


def journal(row, task):
    parent, requests = None, set()
    for i, e in enumerate(row["events"], 1):
        request = e["request_id"]
        require(e["seq"] == i and e["task_id"] == task and e["trace_id"] == task + "-trace"
                and request not in requests and e["parent_event_id"] == parent, "event order")
        requests.add(request)
        parent = digest([1, task, task + "-trace", i, request, packed(e["payload"]),
                         packed(e["reply"]), e["state_digest"], parent])
        require(e["event_id"] == parent, "journal digest")
    require(e["state_digest"] == digest(row["state"]), "final checkpoint")
    return [e["payload"] for e in row["events"]]


def verify(row):
    case = row["scene"]
    task, method, initial = case["task"], case["method"], case["initial"]
    fault, crash, edit = case["fault"], case["crash"], case["edit"]
    goal = GOALS[initial] if edit else initial
    events = journal(row, task)
    require(events[0] == dict(kind="start", task=task, initial=initial, method=method), "start")
    procs, actions = row["processes"], row["actions"]
    require(len(procs) == len({p["pid"] for p in procs}) == 1 + crash
            and procs[-1]["exit_code"] == 0 and (not crash or procs[0]["exit_code"] != 0), "process")
    blocked = bool(fault) or crash and method == "cursor"
    require(len(actions) == (6 if blocked else 7), "actions")
    receipts = [a["receipt"] for a in actions]
    cmds = [r["command"] for r in receipts]
    op = cmds[5]["operation_id"]
    require(len({cmd["operation_id"] for cmd in cmds}) == len(actions), "duplicate operation")
    require([e["command"] for e in events if e["kind"] == "issue"] == cmds, "command binding")
    require([e["receipt"] for e in events if e["kind"] == "result"] == receipts[:5 if blocked else 7],
            "confirmation")
    require(row["amendment"] == (dict(goal=goal, ns=receipts[2]["ns"], after=cmds[2]["operation_id"])
                                if edit else None), "amendment")
    if edit:
        require(events[7] == dict(kind="amend", goal=goal) and row["events"][7]["reply"]["held"], "lost grip")
    if crash:
        saved = row["at_crash"]
        event = row["events"][11 + int(edit)]
        require(event["event_id"] == row["event_at_crash"] and event["state_digest"] == digest(saved)
                and saved["held"] and saved["cursor"] == 5
                and saved["pending"] == (True if method == "cursor" else cmds[5]), "crash state")
    queries = row["queries"]
    require(len(queries) == int(crash and method != "cursor"), "query count")
    if queries:
        query = queries[0]
        require(query["pid"] == procs[-1]["pid"] and query["operation_id"] == op, "operation query")
        if fault == "missing":
            require(query["reply"] is None, "missing")
        elif fault == "wrong_id":
            require(query["reply"]["command"]["operation_id"] != op, "wrong id")
        else:
            require(query["reply"] == receipts[5], "reconciliation")
    checks = row["inspections"]
    require(len(checks) == int(not blocked or fault == "wrong_tray"), "inspection count")
    t = row["initial"]["ns"]
    z = row["initial"]["xyz"][2]
    require(row["initial"]["contacts"] == ["pickup"] and abs(z - .118) < .001, "initial")
    grips, recontacts, rail = [], 0, False
    for i, action in enumerate(actions):
        cmd, frames = cmds[i], action["frames"]
        require(len(frames) == 18 and action["pid"] == procs[int(i == 6 and crash)]["pid"], "dispatch")
        require(cmd["task_id"] == task and cmd["trace_id"] == task + "-trace"
                and cmd["revision"] == int(i >= 3 and edit) and cmd["binding"] == "so101-sim@1.0.0"
                and cmd["object_id"] == "item" and cmd["stage"] == STAGES[i], "binding")
        for f in frames:
            t += 50_000_000
            require(f["ns"] == t and len(f["joints"]) == len(f["targets"]) == 6, "sample")
            contacts = set(f["contacts"])
            grips.append({"fixed", "moving"} <= contacts)
            rail |= any("rail" in k for k in contacts)
            recontacts += int(i == 6 and bool({"fixed", "moving"} & contacts))
        require(receipts[i]["ns"] == t and receipts[i]["status"] == "applied", "receipt")
        if i == 5 and checks:
            t += 50_000_000
            check = checks[0]
            require(check["pid"] == procs[-1]["pid"] and check["operation_id"] == op
                    and check["observation"]["ns"] == t, "fresh inspection")
            require((check["observation"] != check["reply"]) == (fault == "wrong_tray"), "inspection")
    runs = sum(pair and not earlier for pair, earlier in zip(grips, [False] + grips))
    require(runs == 1 and not grips[-1], "grip count")
    lift = actions[2]["frames"][-3:]
    height = min(f["xyz"][2] - z for f in lift)
    require(height > .020 and all(f["contacts"] == ["fixed", "moving"] for f in lift), "lift")
    require(all({"fixed", "moving"} <= set(f["contacts"]) for f in actions[3]["frames"]), "transport")

    def distance(f):
        return math.dist(f["xyz"][:2], row["trays"][goal][:2])

    def landed(f):
        return f["contacts"] == [goal] and abs(f["xyz"][2] - z) <= .003 and distance(f) <= .015

    release = all(landed(f) for f in actions[5]["frames"][-3:])
    final = actions[-1]["frames"][-3:]
    placed = release and all(landed(f) for f in final)
    signed = not blocked and placed and landed(checks[0]["observation"]) and all(
        cmd["goal"] == (initial if i < 3 else goal) for i, cmd in enumerate(cmds))
    require(row["state"]["outcome"] == row["result"]["outcome"], "status")
    if blocked:
        require(row["state"]["pending"] and row["state"]["outcome"] != "complete", "unsafe completion")
    else:
        require(row["state"]["outcome"] == "complete" and not row["state"]["held"]
                and row["state"]["pending"] is None, "closed")
    return dict(success=int(signed), placed=int(placed), recovered=int(crash and not blocked),
                incorrect_completion=int(not signed and not blocked), query=len(queries),
                commands=len(actions), launches=len(procs), kills=int(crash), blocked=int(blocked),
                rail_touch=int(rail), retreat_touch=int(recontacts > 0), dual_grip_runs=runs,
                height_mm=round(height*1000, 3), error_mm=round(max(map(distance, final))*1000, 3))


def summary(path=SOURCE):
    data = json.loads(gzip.decompress(path.read_bytes()))
    rows = data["trials"]
    require(len(rows) == 67 and data["mujoco"] == "3.17.0" and data["pans"] == {"drop": .48, "other": -.343},
            "panel")
    report = dict(sha256=sha256(path.read_bytes()).hexdigest(), counts={}, faults={}, trials={})
    matrix = product(GOALS, (.020, .026), (False, True), (False, True))
    expected = [dict(task=f"C{i:02d}-{m}", initial=side, mass=mass, edit=edit, crash=crash,
                     method=m, fault="") for i, (side, mass, edit, crash) in enumerate(matrix) for m in METHODS]
    expected.extend(dict(task="fault-" + f, initial="drop", mass=.020, edit=True, crash=True,
                         method="trek", fault=f) for f in ("wrong_id", "missing", "wrong_tray"))
    for row, scene in zip(rows, expected):
        require(row["scene"] == scene, "design")
        counts = verify(row)
        report["trials"][scene["task"]] = counts
        if scene["fault"]:
            report["faults"][scene["fault"]] = row["state"]["outcome"]
        else:
            total = report["counts"].setdefault(scene["method"], Counter())
            total.update({k: v for k, v in counts.items() if type(v) is int})
            total["n"] += 1
    return report


if __name__ == "__main__":
    result = summary()
    require(result == json.loads(SUMMARY.read_bytes()), "summary mismatch")
    print(result["counts"], result["faults"])
