"""SDD-161. Reconcile each order against external truth, journal and the frozen E1-E5 scorer."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from tests.system.sdd161_audit import audit
from tests.system.sdd161_world import SCENES, World
from tests.system.trek_bench.catalog import digest, encode, require
from tests.system.trek_bench.mission import score, validate

ROOT = Path(__file__).resolve().parents[2]
ORDER = "把这层的会议室都检查一遍。只在门口观察，有人或看不清就标记待复核。电量低先回桩充电，回来接着查。最后回到出发点，报告检查结果。"
EXCLUDE = "东区的会议室先别去了，其他照旧。"
EDITS = (
    ("progress", 0, "还剩哪些房间？", "status", 0, False),
    ("skip", 0, EXCLUDE, "revised", 1, False),
    ("stale", 0, "恢复检查东区。", "stale_revision", 1, False),
    ("skip", 0, EXCLUDE, "revised", 1, True),
    ("west", 1, "优先检查西区。", "revised", 2, False),
)
BUDGET = 120_000
OBSERVER = "external-floor-replay"


def sources():
    paths = ("navigation/open_floor/*.py", "navigation/verifier_http.py", "edge_contracts/open_floor.py",
             "edge_contracts/patrol_work_order.py", "edge_contracts/occupancy.py",
             "edge_contracts/service_directory.py", "edge_contracts/trace_content.py",
             "exploration/frontier.py", "exploration/survey_*.py", "tests/system/sdd161*.py",
             "tests/system/sdd155_world.py", "tests/system/sdd155_extract.py", "docs/evidence/sdd155/floors.json",
             "tests/system/trek_bench/mission.py", "tests/system/trek_bench/catalog.py")
    return {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for pattern in paths for p in sorted(ROOT.glob(pattern))}


def plan(scene, mode, fault, task_id):
    # Never sent to the policy. The conditional goal set is fixed before the first step.
    require(scene in SCENES and mode in ("original","edited") and type(fault) is bool, "invalid_condition")
    goals = {door["entity_id"]: dict(required=True, effect=True, from_ms=0, until_ms=BUDGET+1)
             for door in World(scene).truth() if door["category"] == "会议室"
             and (mode == "original" or door["zone"] != "东区")}
    task = dict(task_id=task_id, restart=fault,
                family="unknown-floor", scene=scene, text=ORDER, feasible=True,
                budget_ms=BUDGET, goals=goals, edits=EDITS if mode == "edited" else [],
                constraints=["coverage", "doorway", "return", "energy", "revision", "checkpoint"])
    return dict(schema="trek.orders.v1", observer=OBSERVER, executor="mission.floor", tasks=[task])


def _events(run):
    events = iter(run["events"])
    parent = None
    count = 0

    def consume(req, kind, **extra):
        nonlocal parent, count
        event = next(events, None)
        count += 1
        payload = dict(task_id=run["task_id"], trace_id=run["trace_id"], binding=run["binding"],
                       request_id=req, kind=kind, **extra)
        require(event is not None and encode(event["payload"]) == encode(payload), "unmatched_request")
        reply = event["reply"]
        key = [1, run["task_id"], run["trace_id"], count, req,
               encode(payload).decode(), encode(reply).decode(), event["state_digest"], parent]
        require(event["event_id"] == digest(key) and event["parent_event_id"] == parent
                and event["seq"] == count and event["task_id"] == run["task_id"]
                and event["trace_id"] == run["trace_id"] and event["request_id"] == req
                and reply["replayed"] is False, "broken_event_chain")
        parent = event["event_id"]
        return reply

    require(consume("start", "start", text=ORDER) == run["start"], "wrong_start")
    edits = EDITS if run["mode"] == "edited" else ()
    require(len(run["edits"]) == len(edits) and len(run["records"]) == len(run["timeline"]) == len(run["acceptances"]),
            "missing_interactions")
    previous = 0
    charged = False
    for i, (rec, times) in enumerate(zip(run["records"], run["timeline"])):
        issued, done, settled = times
        require(all(type(v) is int for v in times) and previous <= issued <= done <= settled, "bad_clock")
        previous = settled
        cmd = rec["command"]
        require(encode(run["acceptances"][i]) == encode(dict(operation_id=cmd["operation_id"],
                revision=cmd["revision"], frame=i, command_sha256=digest(cmd))), "unmatched_admission")
        proposal = consume(f"step-{i}", "step", observation=rec["observation"])
        require(encode(proposal["command"]) == encode(cmd)
                and proposal["summary"]["operation_id"] == cmd["operation_id"], "unmatched_effect")
        if i == 0:
            prior = issued
            for item, (req, rev, text, decision, new_rev, replay) in zip(run["edits"], edits):
                reply = item["reply"]
                require([item["request_id"], item["revision"], item["text"]] == [req,rev,text]
                        and prior <= item["sent_us"] <= item["answered_us"] <= done
                        and reply["replayed"] is replay and reply["decision"] == decision
                        and reply["summary"]["revision"] == new_rev
                        and reply["summary"]["operation_id"] == cmd["operation_id"], "incorrect_edit")
                excluded = ["东区"] if new_rev else []
                remaining = sorted(d["entity_id"] for d in rec["observation"]["doors"]
                                   if d["category"] == "会议室" and d["zone"] not in excluded)
                info = reply["summary"]
                require(info["excluded"] == excluded and info["known_remaining"] == remaining
                        and info["priority"] == ("西区" if new_rev == 2 else None)
                        and info["checked"] == 0, "incorrect_progress")
                prior = item["answered_us"]
                if not replay:
                    require(consume(req, "dialogue", revision=rev, text=text) == reply, "missing_edit")
                else:
                    require(reply == dict(run["edits"][1]["reply"], replayed=True), "duplicate_revision")
        ack = consume(f"ack-{i}", "ack", receipt=rec["receipt"])["summary"]
        require(ack["operation_id"] is None and ack["frame"] == i+1, "unsettled")
        if cmd["kind"] == "charge" and not charged:
            charged = True
            cp = run["checkpoint"]
            require(cp["before"] == proposal["summary"] and cp["settled"] == ack
                    and cp["effect"] == rec["receipt"]["event_id"] and ack["charges"] == 1
                    and ack["revision"] == cmd["revision"] and ack["checked"] == cp["before"]["checked"],
                    "wrong_checkpoint")
            require(run["queries"] == ([cmd["operation_id"]] if run["fault"] else []), "wrong_query_count")
            if run["fault"]:
                require(type(cp["exit_code"]) is int and cp["exit_code"] != 0 and cp["reloaded"] == cp["before"]
                        and cp["query"] == dict(operation_id=cmd["operation_id"], event_id=cp["effect"])
                        and cp["duplicate_step"] == dict(proposal, command=None, replayed=True), "wrong_recovery")
            else:
                require(set(cp) == {"before","effect","settled"}, "unexpected_restart")
    final = consume(f"step-{len(run['records'])}", "step", observation=run["final_observation"])
    require(next(events, None) is None and final["command"] is None
            and final["summary"]["status"] == "RETURNED" and final["summary"]["report"] == run["report"]
            and type(run["elapsed_us"]) is int and previous <= run["elapsed_us"] <= 1000*BUDGET, "wrong_terminal")
    return parent


def review(run):
    protocol = plan(run["scene"], run["mode"], run["fault"], run["task_id"])
    task = protocol["tasks"][0]
    require(run["task_id"] == task["task_id"] and run["trace_id"] == "trace-"+run["task_id"]
            and run["plan_sha256"] == validate(protocol), "wrong_plan")
    metrics = audit(run)
    head = _events(run)
    elapsed = run["elapsed_us"]//1000
    effects, path = [], []
    for rec, (_, done, settled) in zip(run["records"], run["timeline"]):
        cmd, witness = rec["command"], rec["receipt"]
        path.append([cmd["point"], cmd["kind"], cmd["revision"], cmd.get("entity_id"),
                     witness["energy"], witness.get("outcome")])
        if cmd["kind"] == "inspect":
            data = dict(task_id=run["task_id"], trace_id=run["trace_id"],
                        operation_id=cmd["operation_id"], goal=cmd["entity_id"])
            effects.extend([dict(data, time_ms=done//1000, kind="effect", event_id=witness["event_id"]),
                            dict(data, time_ms=settled//1000, kind="witness", verified=True,
                                 event_id="audit-"+digest(rec), source=OBSERVER)])
    # The above two audits must both pass before any constraint can be certified.
    observed = dict(task_id=run["task_id"], trace_id=run["trace_id"], input_sha256=digest(ORDER),
                    observer=OBSERVER, status="succeeded", elapsed_ms=elapsed,
                    continuous_evidence=True, report_correct=True, human_takeovers=0,
                    constraints=dict.fromkeys(task["constraints"], True), events=effects)
    graded = score(protocol, dict(plan_sha256=run["plan_sha256"], records=[observed]))
    require(graded["success"] == [1,1] and graded["false_success"] == [0,1], "order_failed")
    return dict(metrics, scene=run["scene"], mode=run["mode"], fault=run["fault"], task_id=run["task_id"],
                elapsed_ms=elapsed, path_sha256=digest(path), head=head, plan_sha256=run["plan_sha256"],
                dialogue_us=[i["answered_us"]-i["sent_us"] for i in run["edits"]],
                charge_window_us=[end-done for rec, (_,done,end) in zip(run["records"], run["timeline"])
                                  if rec["command"]["kind"] == "charge"][0],
                success=graded["success"][0])


def summarize(rows):
    table = {(r["scene"], r["mode"], r["fault"]):r for r in rows}
    require(len({r["task_id"] for r in rows}) == len(rows) == len(table) == 4*len(SCENES), "incomplete_pairs")
    for scene in SCENES:
        for mode in ("original", "edited"):
            require(table[scene,mode,False]["path_sha256"] == table[scene,mode,True]["path_sha256"],
                    "recovery_path_diverged")
        for fault in (False, True):
            a, b = table[scene,"original",fault], table[scene,"edited",fault]
            require(len(set(a["visits"])-set(b["visits"])) == 1 and not set(b["visits"])-set(a["visits"]),
                    "edit_did_not_change_effects")
            if scene == "detour":
                require(b["priority_choices"] and a["visits"][0] != b["visits"][0], "ineffective_priority")
    totals = {key:sum(r[key] for r in rows) for key in
              ("success","frames","moves","checked","required","review","charges","excluded","priority_choices")}
    totals["stale_east_checks_if_frozen"] = sum(
        len(set(table[scene,"original",fault]["visits"]) - set(table[scene,"edited",fault]["visits"]))
        for scene in SCENES for fault in (False, True))
    return dict(schema="trek.open-floor.dev.v1", totals=totals, rows=rows)
