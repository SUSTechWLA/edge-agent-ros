"""SDD-122 v1.0.0. Replay a bounded XLeRobot review order. No actuator or model API."""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

import field_route

DIR = Path(__file__).resolve().parents[2] / "evidence/sdd122"
FILE = DIR / "mission.json"
ROUTE = DIR / "route.json"
SCHEMA = "edge.xlerobot.mission.v1"
ORDER = ("请巡检广场、林荫道、庭院和北路口。遇到封路就重新规划，先到广场核对标准件的抓放。"
         "只有连续失抓才练习调整接近高度，独立复验全部通过才换版。到各站复查对应工件，保留未通过的记录。"
         "检查中断时按原单对账续办，最后汇报。")
SITES = {"广场": "plaza.open_square", "林荫道": "avenue.tree_canopy",
         "庭院": "courtyard.building_gate", "北路口": "junction.north_hub"}
STEPS = (
    ("start", "核对任务范围", "工单与站点匹配"),
    ("route", "规划巡检路线", "核实原路线和站序"),
    ("detour", "封路后重新规划", "保留封路决策点之前的已行路线"),
    ("inspect", "广场核对标准件", "到站并核对独立抓放记录"),
    ("failure", "定位失抓原因", "连续失抓且闭爪前发生接触和下移"),
    ("practice", "隔离练习", "选择首个全通过的接近高度"),
    ("promote", "独立复验与换版", "八组新布局全部通过且无回退"),
    ("resume", "重启后对账", "原操作号、回执与候选摘要一致"),
    ("transfer", "分站核验", "逐域配对复查，不继承通过资格"),
    ("report", "提交巡检报告", "保留未通过样例"),
)
# Projection excludes private command IDs. SHA-256 covers the full public observation set.
CROP = "aa3f8a2f80c8a8968e8a87392667ce44020d2fa366dabb6cbfb49d1321730997"
PROJECTION = "0d97300ac668e1157fa8e8d20727b12bcfdfafbeac9c838c0c3e14c224e4a352"
ORIGINAL = {
    "observations_sha256": "733d01ff0145725edca624306f2c2536f4f6d594c0f1712a7402b208004ea5d5",
    "decisions_sha256": "a3011a3deba3b95a1bebc2ec20156cea7d7c0fe945eb0d9b74cb6d4c18d068ac",
    "candidate": "1fd72b53fe06732fc31fcf2548a6dd7e24116b1e61b684e29fd6225732de25d2",
}


class Blocked(ValueError):
    """Incomplete evidence and unsupported orders cannot produce a successful report."""


def check(ok, code):
    if not ok:
        raise Blocked(code)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def parse_order(order):
    """Closed Chinese grammar. Refuse unrelated intents or relaxed acceptance thresholds."""
    check(type(order) is str and 0 < len(order) <= 512, "unsupported_order")
    text = re.sub(r"\s+", "", order).replace(",", "，").replace(";", "。").replace("；", "。")
    match = re.fullmatch(
        r"(?:请)?(?:巡检|巡查)(?P<stations>[^。]+)。遇到封路就(?:重新规划|改道)，先到(?P<first>[^。]+?)核对"
        r"(?P<item>标准件|细件|圆柱件)的抓放。只有连续失抓才练习调整接近高度，独立复验全部通过才换版。"
        r"到各站复查对应工件，保留(?:未通过|失败)的记录。检查中断时按原单对账续办，最后(?:汇报|提交报告)。?", text)
    check(match, "unsupported_order")
    sequence = re.split("[、和]", match["stations"])
    check(sequence == list(SITES) and sequence[0] == match["first"] and match["item"] == "标准件",
          "unavailable_scope")
    return dict(sites=[SITES[s] for s in sequence], source_site=SITES[match["first"]],
                object_family="standard", on_closure="replan", only_on_incidents=True,
                validation_pairs=8, preserve_failures=True, resume="reconcile_first")


def check_route(route, intent):
    grid, stations, resolution = route["grid"], route["stations"], route["res"]
    check(resolution == .4 and [s["id"] for s in stations] == intent["sites"]
          and [s["name"] for s in stations] == list(SITES), "route_scope")
    check(grid and all(len(line) == len(grid[0]) and set(line) <= set("#?.") for line in grid), "map")
    orig, path, i = route["original"], route["path"], route["stop_index"]
    closed = {tuple(p) for p in route["blocked"]}
    check(type(i) is int and 0 <= i < min(len(orig), len(path)) - 1 and orig[:i+1] == path[:i+1]
          and orig != path and any(tuple(p) in closed for p in orig[i+1:]), "detour")
    check(len({tuple(s["xy"]) for s in stations}) == len(stations), "duplicate_station")
    for points, label in ((orig, "original_m"), (path, "distance_m")):
        cursor, length = 0, 0.
        check(points[0] == points[-1] == stations[-1]["xy"], "base")
        for idx, (x, y) in enumerate(points):
            check(type(x) is int and type(y) is int and 0 <= y < len(grid) and 0 <= x < len(grid[y])
                  and grid[y][x] == "." and (points is orig or (x, y) not in closed), "impassable")
            if idx:
                step = math.dist(points[idx-1], points[idx])
                check(0 < step <= math.sqrt(2), "route_gap")
                length += resolution * step
            if cursor < len(stations) and points[idx] == stations[cursor]["xy"]:
                cursor += 1
        check(cursor == len(stations) and abs(length - route[label]) <= .01, "distance_or_stops")
    check(route["source_sha256"] == field_route.SOURCE and len(route.get("visits", ())) == len(stations)
          and len(route.get("scans", ())) == len(stations)
          and all(len(rays) == 72 for rays in route["scans"]), "arrival_evidence")
    check(digest({k: route[k] for k in ("grid", "stations", "res", "source_sha256")}) == CROP,
          "crop_changed")
    check(digest(route) == digest(field_route.replay(route)), "route_reconstruction")
    return dict(original_m=route["original_m"], distance_m=route["distance_m"], stop_index=i,
                station_count=len(stations), blocked_cells=len(closed))


def batch(data, group, arm, required):
    definition = data["groups"][group]
    cases = definition["cases"]
    check(definition["body"] == "xl" and len(cases) == required, "group")
    rows = []
    for index, case in enumerate(cases):
        key = f"{group}-{arm}-{index}"
        row = data["records"].get(key)
        check(row and row["run_id"] == key and row["layout"] == digest(case), "run_binding")
        # SDD-107 Scope uses the default JSON separators.
        expected = [definition["profile"], "keyed_pick_place", case["shape"], case["site"]]
        check(row["scope"] == sha256(json.dumps(expected).encode()).hexdigest(), "scope")
        check(row["receipts"] == 7 and row["dock_mm"] < 20 and row["dock_mm"] >= 0, "handoff")
        valid = (row["grip_contacts"] == 2 and row["lift_mm"] > 35 and row["lifted"] and row["placed"]
                 and 0 <= row["position_error_mm"] <= 14 and 0 <= row["angle_error_deg"] <= 10)
        check(valid is row["success"] and valid == (row["reason"] == "verified"), "effect_conflict")
        check((row["clearance_m"] is None) == (arm == "direct"), "arm")
        rows.append(row)
    check(len({r["layout"] for r in rows}) == required and len({r["scope"] for r in rows}) == 1, "layout")
    return rows


def safe(row, clearance_mm):
    return (row["success"] and not row["approach_contact"] and abs(row["reach_mm"]) <= 2
            and row["pregrasp_mm"] >= 0 and abs(row["pregrasp_mm"] - clearance_mm) <= 2)


def incident_score(rows):
    """SDD-115 global test only. Four bets, failure budget .25, global alpha .025."""
    scores = [1.] * 4
    prefix = []
    for r in rows:
        incident = (not r["success"] and not r["placed"] and r["reason"] == "grip_lost"
                    and r["pregrasp_mm"] < 0 and r["approach_contact"]
                    and r["reach_mm"] < -35 and r["grip_contacts"] < 2)
        scores = [s * (1 + 3 * u if incident else 1 - u) for s, u in zip(scores, (.2, .45, .7, .95))]
        prefix.append(round(sum(scores) / len(scores), 6))
    return prefix


def practice(data, direct):
    check(len(direct) == 4 and incident_score(direct)[-1] >= 40, "unconfirmed_incident")
    step_mm = max(1, min(10, math.ceil(max(-r["pregrasp_mm"] for r in direct) / 4)))
    setting = 0
    probes, results = [], []
    for i in range(6):
        rows = batch(data, "source", f"probe{i}", 4)
        check(all(r["clearance_m"] == setting / 1000 for r in rows), "probe_order")
        count = sum(safe(r, setting) for r in rows)
        probes.extend(rows)
        results.append(dict(clearance_mm=setting, successes=count, total=len(rows)))
        if count == len(rows):
            return dict(clearance_mm=setting, probes=results, candidate_sha256=digest([direct, probes, setting])), probes
        if setting == 45:
            break
        setting = min(45, step_mm if not setting else 2 * setting)
    raise Blocked("practice_budget")


def compare(data, name, frozen, excluded):
    old, new = batch(data, name, "direct", 8), batch(data, name, "challenge", 8)
    case = data["groups"][name]["cases"][0]
    setting = frozen["clearance_mm"]
    check(all(r["layout"] not in excluded and r["clearance_m"] == setting / 1000 for r in new),
          "overlap_or_changed_candidate")
    gained = sum(not a["success"] and b["success"] for a, b in zip(old, new))
    lost = sum(a["success"] and not b["success"] for a, b in zip(old, new))
    failures = [r["run_id"] for r in new if not safe(r, setting)]
    take = not failures and gained > 0 and lost == 0
    return dict(target=name, site=case["site"], shape=case["shape"], total=len(old),
                parent=sum(r["success"] for r in old), successes=sum(r["success"] for r in new),
                gains=gained, losses=lost, failed_run_ids=failures, scope=old[0]["scope"],
                action="eligible_in_simulation" if take else "keep_parent"), old + new


class Journal:
    """A single-order offline consumer. No retries for an intent without an original result."""
    def __init__(self, db, identity, inject):
        self.db, self.identity, self.inject = db, identity, inject
        self.task_id = f"xl-{identity[:16]}"
        self.stages = []
        db.executescript("""
            CREATE TABLE IF NOT EXISTS intent(name TEXT PRIMARY KEY, op TEXT UNIQUE, request_sha TEXT);
            CREATE TABLE IF NOT EXISTS receipt(op TEXT PRIMARY KEY, result TEXT, sha TEXT, state TEXT);
            CREATE TABLE IF NOT EXISTS dispatch(op TEXT);
        """)

    def run(self, name, provider):
        index = len(self.stages)
        check(name == STEPS[index][0], "dependency")
        parent = self.stages[-1]["event_id"] if index else None
        request = digest([self.identity, parent, name])
        op = f"{self.task_id}/{name}"
        db = self.db
        with db:
            db.execute("BEGIN IMMEDIATE")
            found = db.execute("SELECT op,request_sha FROM intent WHERE name=?", (name,)).fetchone()
            if found:
                check(found == (op, request), "order_changed")
            else:
                check(db.execute("SELECT 1 FROM dispatch WHERE op=? UNION ALL SELECT 1 FROM receipt WHERE op=?",
                                 (op, op)).fetchone() is None, "outcome_unknown")
                db.execute("INSERT INTO intent VALUES(?,?,?)", (name, op, request))
        if not found:
            # Non-unique audit log: a repeated delivery would be visible even if its receipt were deduplicated.
            with db:
                db.execute("INSERT INTO dispatch VALUES(?)", (op,))
            outcome = provider()
            with db:
                db.execute("INSERT INTO receipt VALUES(?,?,?,?)",
                           (op, json.dumps(outcome, allow_nan=False), digest([request, outcome]), "received"))
            if self.inject and name == "promote":
                # The simulator already returned its result. Drop the caller before its acknowledgement.
                os._exit(75)
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT result,sha,state FROM receipt WHERE op=?", (op,)).fetchone()
            check(row, "outcome_unknown")
            check(db.execute("SELECT count(*) FROM dispatch WHERE op=?", (op,)).fetchone() == (1,),
                  "dispatch_mismatch")
            outcome = json.loads(row[0])
            check(row[1] == digest([request, outcome]) and row[2] in ("received", "verified", "reconciled"),
                  "receipt_conflict")
            state = row[2]
            if state == "received":
                state = "reconciled" if found else "verified"
                db.execute("UPDATE receipt SET state=? WHERE op=?", (state, op))
        entry = dict(id=name, title=STEPS[index][1], operation_id=op, request_id=request,
                     event_id=digest([op, row[1], state]), parent_event_id=parent,
                     receipt_sha256=row[1], receipt_state=state, **outcome)
        self.stages.append(entry)
        return entry


def item(source, detail, *, status="passed", rows=(), run_id=None, **metrics):
    ids = [r["run_id"] for r in rows]
    check(run_id is None or run_id in ids, "missing_view")
    return dict(source=source, detail=detail, status=status, media=None,
                run_id=run_id, run_ids=ids, metrics=metrics)


def perform(data, route, db, order, *, inject=False):
    intent = parse_order(order)
    check(digest(data) == PROJECTION, "archive_changed")
    records = data["records"]
    for key in ("receipt_set_sha256", "evidence_sha256"):
        check(len({row[key] for row in records.values()}) == len(records), "duplicate_evidence")
    sources = dict(sdd120=dict(**ORIGINAL, projection_sha256=PROJECTION), route_sha256=digest(route))
    identity = digest([SCHEMA, order, sources])
    book = Journal(db, identity, inject)
    book.run("start", lambda: item("order", "从北路口出发，先查广场标准件，再核对各站的工件。", **intent))
    path = check_route(route, intent)
    book.run("route", lambda: item("route", f"原路线长 {path['original_m']:.1f} 米，覆盖四个工位。",
                                  original_m=path["original_m"], station_count=path["station_count"]))
    book.run("detour", lambda: item("route", f"沙盘注入封路，沿已走前缀改道。复核后全程 {path['distance_m']:.1f} 米。",
                                   status="recovered", **path))

    def inspect():
        rows = batch(data, "source", "direct", 4)
        error = round(max(r["dock_mm"] for r in rows), 3)
        return item("sdd120", f"广场四次返程最大停靠误差 {error:.3f} mm。检查抓放时另读工件状态。",
                    rows=rows, run_id=rows[0]["run_id"], dock_max_mm=error, attempts=len(rows))

    observed = book.run("inspect", inspect)
    direct = [records[k] for k in observed["run_ids"]]

    def diagnose():
        scores = incident_score(direct)
        check(scores[-1] >= 40, "unconfirmed_incident")
        return item("sdd120", "连续四次失抓。闭爪前已有接触，工件下移超出 35 mm，先检查接近高度。",
                    status="failed", rows=direct, run_id=direct[0]["run_id"],
                    incident_count=len(direct), threshold=40, scores=scores)

    book.run("failure", diagnose)

    def train():
        proposal, probes = practice(data, direct)
        last = proposal["probes"][-1]
        return item("sdd120", f"先试零净空，再按观测缺口调整。{last['clearance_mm']} mm 方案练习通过 "
                    f"{last['successes']}/{last['total']}，冻结参数等待复验。",
                    rows=probes, run_id=probes[-4]["run_id"], **proposal)

    frozen = book.run("practice", train)["metrics"]
    training = {r["layout"] for r in direct}

    def qualify():
        verdict, rows = compare(data, "validation", frozen, training)
        check(verdict["scope"] == direct[0]["scope"] and verdict["action"] == "eligible_in_simulation",
              "qualification_failed")
        return item("sdd120", f"换用八个独立布局。原方案 {verdict['parent']}/8，新方案 "
                    f"{verdict['successes']}/8，仅在广场标准件仿真范围启用。", rows=rows,
                    run_id="validation-challenge-0", candidate_sha256=frozen["candidate_sha256"], **verdict)

    qualification = book.run("promote", qualify)
    gate = qualification["metrics"]
    check(gate["candidate_sha256"] == frozen["candidate_sha256"] and gate["action"] == "eligible_in_simulation",
          "unqualified")
    check(qualification["receipt_state"] == "reconciled", "checkpoint_missing")
    reconciled = db.execute("SELECT count(*) FROM receipt WHERE state='reconciled'").fetchone()[0]
    check(reconciled == 1, "unexpected_checkpoint")
    count, unique = db.execute("SELECT count(*),count(DISTINCT op) FROM dispatch").fetchone()
    book.run("resume", lambda: item(
        "injection", "换版回执已落盘，注入进程退出。重启后核对原操作号和摘要，不重复换版。",
        status="recovered", rows=[records[qualification["run_id"]]], run_id=qualification["run_id"],
        reconciled_op=qualification["operation_id"], confirmed_sha256=qualification["receipt_sha256"],
        duplicates=count-unique, reconciled=reconciled, injected=True))
    excluded = training | {records[k]["layout"] for k in qualification["run_ids"]}

    def transfer():
        results, all_rows = [], []
        for station in intent["sites"]:
            for target, g in sorted(data["groups"].items()):
                if target.startswith("xl-") and g["cases"][0]["site"] == station:
                    verdict, rows = compare(data, target, frozen, excluded)
                    results.append(verdict)
                    all_rows.extend(rows)
        check({r["site"] for r in results} == set(intent["sites"]), "missing_station")
        succeeded = sum(r["successes"] for r in results)
        total = sum(r["total"] for r in results)
        held = [r for r in results if r["action"] == "keep_parent"]
        example = next((k for r in held if r["shape"] == "slim" for k in r["failed_run_ids"]), None)
        return item("sdd120", f"四站六组配对复查，候选通过 {succeeded}/{total}。广场细件和圆柱件仍有失抓。",
                    status="blocked" if held else "passed", rows=all_rows, run_id=example, transfers=results)

    targets = book.run("transfer", transfer)["metrics"]["transfers"]
    failed = [key for t in targets for key in t["failed_run_ids"]]
    eligible = sum(t["action"] == "eligible_in_simulation" for t in targets)
    summary = dict(status="partial" if eligible < len(targets) else "complete",
                   validation_successes=gate["successes"], validation_total=gate["total"],
                   transfer_successes=sum(t["successes"] for t in targets),
                   transfer_total=sum(t["total"] for t in targets),
                   eligible=eligible, groups=len(targets), failed_run_ids=failed,
                   clearance_mm=frozen["clearance_mm"], records=len(records),
                   reconciled=reconciled, duplicates=count-unique)
    book.run("report", lambda: item(
        "ledger", f"已完成复查。{eligible}/{len(targets)} 组满足仿真换版条件，"
        f"保留 {len(failed)} 次失败，未通过的工件继续隔离。", **summary))
    check(db.execute("SELECT count(*),count(DISTINCT op) FROM dispatch").fetchone()
          == (len(STEPS), len(STEPS)), "dispatch_mismatch")
    check({key for step in book.stages for key in step["run_ids"]} == set(records), "unused_or_missing_run")
    plan = [dict(id=k, title=title, guard=guard, depends_on=[STEPS[i-1][0]] if i else [])
            for i, (k, title, guard) in enumerate(STEPS)]
    return dict(schema=SCHEMA, task_id=book.task_id, trace_id=identity, order=order, plan=plan,
                stages=book.stages, summary=summary, sources=sources, transfers=targets, **data)


def run(ledger, order=ORDER, *, interrupt=False):
    parse_order(order)
    raw = json.loads(FILE.read_bytes())
    data = {key: raw[key] for key in ("groups", "records")}
    route = json.loads(ROUTE.read_bytes())
    if not interrupt and not ledger.exists():
        child = subprocess.run([sys.executable, "-E", "-s", "-B", str(Path(__file__).resolve()),
                                "--ledger", str(ledger), "--order", order, "--interrupt"],
                               timeout=20, capture_output=True)
        check(child.returncode == 75 and ledger.is_file(), "interruption_not_reached")
    with closing(sqlite3.connect(ledger)) as db:
        return perform(data, route, db, order, inject=interrupt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, help="Private, single-order SQLite ledger")
    parser.add_argument("--order", default=ORDER)
    parser.add_argument("--interrupt", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--write", action="store_true", help="Regenerate the checked-in default projection")
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            result = run(args.ledger or Path(tmp)/"mission.sqlite", args.order, interrupt=args.interrupt)
        if args.write:
            check(args.order == ORDER, "noncanonical_order")
            FILE.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True,
                                       separators=(",", ":")) + "\n", encoding="utf8", newline="\n")
        elif args.order == ORDER:
            check(digest(result) == digest(json.loads(FILE.read_bytes())), "published_record_changed")
        print(json.dumps(result["summary"], sort_keys=True))
        return 0
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as error:
        print(json.dumps(dict(status="blocked", reason=str(error) if isinstance(error, Blocked) else "missing_evidence")))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
