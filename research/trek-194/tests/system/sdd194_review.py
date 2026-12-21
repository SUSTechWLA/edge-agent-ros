"""SDD-194 AC-4. Reconstruct all decisions and station effects offline. Never contact an adapter."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from edge_contracts import initiative
from edge_contracts.descriptor import validate_instance
from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest, encode
from edge_contracts.skill_catalog import distinct_object
from navigation.initiative import semantics, session
from tests.system import sdd187_review as previous
from tests.system import sdd194_extra as extra
from tests.system import sdd194_study as study
from tests.system.sdd193_review import timing

ARMS = tuple("ABCDEFH")
OP = "shift/step/1"


def _route(arm, role):
    if arm in ("A", "C", "H"):
        return "local", "station_profile"
    if arm in ("B", "D"):
        return "cloud", "station_profile"
    if role in (initiative.REVIEW, initiative.RECHECK):
        return ("cloud", "review_conflict") if arm == "E" else ("local", "offline_before_send")
    return "local", "local_first"


def _check_calls(row, arm, catalog, asked, seen):
    calls, events = row["calls"], row["events"]
    adaptive = arm not in ("A", "B")
    roles = semantics.roles(catalog, adaptive=adaptive, compact=arm == "H")
    require(type(row["llm_calls"]) is int and row["llm_calls"] == len(calls) == len(asked)
            and len(calls) == len({c["role"] for c in calls}) <= (4 if adaptive else 3), "count")
    require(row["known"] == semantics.known(row["text"]) and not (row["known"] and calls), "known")
    # The HTTP task page only retains the last 128 events. Never infer non-dispatch from a suffix.
    require(0 < len(events) <= 128, "event_page")
    if events[0] == "accepted":
        expected = [e for c in calls for e in ("model.request",
                    "model.response" if c["status"] == "accepted" else "model.error")]
        require([e for e in events if e.startswith("model.")] == expected, "model_events")
        require(events.count("dispatch") == int(bool(row["steps"])), "dispatch")
    else:
        require(len(events) == 128, "truncated_events")
    route_hash = digest(study.routes(arm))
    for call, (role, facts, revision) in zip(calls, asked):
        route, decision = _route(arm, role)
        require(call["role"] == role and type(call["revision"]) is int and call["revision"] == revision
                and (call["route"], call["decision"]) == (route, decision), "call_policy")
        ctx = call["context"]
        key = ctx["call_id"]
        op = OP if role in (initiative.RESOLVE, initiative.RECHECK) else None
        require(key and key not in seen and key == ctx["request_id"] and ctx["parent_event_id"]
                and ctx["task_id"] == ctx["trace_id"] == "shift"
                and ctx.get("operation_id") == op, "association")
        seen.add(key)
        profile = study.LOCAL_PROFILE if route == "local" else study.CLOUD_PROFILE
        prompt, schema = roles[role]
        body = dict(model=profile["model"], stream=False, options=profile["options"],
                    expected_route_sha256=route_hash, think=profile["think"], format=schema,
                    messages=[dict(role="system", content=prompt),
                              dict(role="user", content=encode(facts).decode())])
        if call["status"] == "rejected":
            require(call["proposal"] is None and call["error"] and row["state"] != "SUCCEEDED"
                    and call["input_sha256"] in (None, digest(body)), "rejection")
            continue
        adapter = call["adapter"]
        require(call["status"] == "accepted" and not call["error"]
                and call["input_sha256"] == digest(body) and call["output_sha256"] == digest(call["proposal"])
                and adapter["route_sha256"] == route_hash and adapter["alias"] == profile["model"]
                and adapter["provider"] == ("llamacpp" if route == "local" else "deepseek"), "advice")
        validate_instance(schema, call["proposal"])


def check_row(row, trial, arm, seen=None):
    """Replay the frozen proposals, reconstruct each command, then ask the original independent verifier."""
    require(arm in ARMS, "arm")
    key, group, spec, env = trial
    adaptive = arm not in ("A", "B")
    site, verify = study.world(*trial, adaptive)
    catalog = site.catalog()
    require(row["key"] == key and row["group"] == group and digest(row["spec"]) == digest(spec)
            and row["text"] == spec["text"] and row["initial"] == digest(site.view()), "case")
    require(type(row["elapsed_ms"]) is int and row["elapsed_ms"] >= 0, "elapsed")
    calls, asked = row["calls"], []

    def ask(role, facts, revision):
        # Compare every role, revision and actual input after replay, outside any
        # application exception handler that could convert a mismatch into a refusal.
        asked.append((role, facts, revision))
        require(len(asked) <= len(calls), "missing_advice")
        call = calls[len(asked) - 1]
        if call["status"] == "rejected":
            raise ValueError("advice_rejected")
        return call["proposal"]

    goals = None
    if row["goals"] is not None or calls:
        try:
            goals = semantics.decompose(spec["text"], catalog, ask, adaptive=adaptive, compact=arm == "H")
        except ValueError:
            pass  # The original planner can reject an unsupported or incomplete proposal.
    require(row["goals"] == goals, "unapproved_goal")
    report = None
    if row["steps"]:
        require(goals and len(row["steps"]) == 1 and row["steps"][0]["operation"] == OP, "step_identity")
        try:
            report = session.run(
                ":memory:", "initiative/" + digest(OP), dict(trace=dict(trace_id="shift")),
                dict(order=spec["text"], goals=goals, catalog=catalog), site, ask, lambda: True,
                adaptive=adaptive,
            )
        except ValueError:
            # A station refusal may follow real effects. Keep and compare them below.
            require(row["state"] != "SUCCEEDED", "failed_execution")
    _check_calls(row, arm, catalog, asked, seen if seen is not None else set())
    effects = row["effects"]
    require(len(effects) <= 1024 and digest(effects) == digest(site.receipts), "effects")
    for n, receipt in enumerate(effects, 1):
        op = receipt["command"]["operation_id"]
        require(op == f"initiative/{digest(OP)}/{n}" and digest(site.query(op)) == digest(receipt), "operation")
    if report and report["refusal"]:
        report = None
    require(row["receipt_sha256"] == digest(report or {}) and row["choice"] == (report or {}).get("transfer"),
            "report_digest")
    accepted = row["state"] == "SUCCEEDED"
    if report:
        verify = verify or getattr(site, "verify", None) or (lambda data: study.old.check(site, data))
        require(verify(report) is accepted, "independent_check")
    else:
        require(not accepted, "missing_report")
    if env is study.old.floor:
        native = site.native.row
        require(len(row["attempts"]) <= 48 and row["world"] == native["world_sha256"]
                and row["edits"] == native["edits"] and digest(row["attempts"]) == digest(native["attempts"]),
                "floor")
    require(digest(row["audit"]) == digest(site.audit()), "score")
    if accepted:
        require(row["audit"]["success"] is True and row["events"][-1] == "verified"
                and row["steps"] == [dict(operation=OP, status="SUCCEEDED", checks=["pass"])], "agent")


def _negative(row):
    return row["spec"].get("group", "positive") != "positive"


def summary(rows):
    result = previous.summary(rows)
    negative = [r for r in rows if _negative(r)]
    calls = [c for r in rows for c in r["calls"]]
    result.update(
        positive=len(rows) - len(negative), negative=len(negative),
        stopped=sum(extra.stop_passed(r) for r in negative),
        zero_calls=sum(not r["calls"] for r in rows),
        local_calls=sum(c["route"] == "local" for c in calls),
        cloud_calls=sum(c["route"] == "cloud" for c in calls),
        roles=dict(Counter(c["role"] for c in calls)),
        decisions=dict(Counter(c["decision"] for c in calls)),
        unsigned_deliveries=[r["key"] for r in rows if r["audit"].get("places") and r["state"] != "SUCCEEDED"],
        failed_positive=[r["key"] for r in rows if not _negative(r) and r["state"] != "SUCCEEDED"],
        failed_stop=[r["key"] for r in negative if not extra.stop_passed(r)],
        task=timing([r["elapsed_ms"] for r in rows]),
        inference=timing([c["elapsed_ms"] for c in calls]) if calls else None,
    )
    return result


def review(rows, arm):
    require(arm in ARMS, "arm")
    matrix = study.trials()
    require([r["key"] for r in rows] == [t[0] for t in matrix], "matrix")
    groups, seen = defaultdict(list), set()
    for row, trial in zip(rows, matrix):
        try:
            check_row(row, trial, arm, seen)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError(f"{row['key']}: {exc}") from exc
        group = "negative" if row["group"] == "development" and _negative(row) else row["group"]
        groups[group].append(row)
    original, more = summary(rows[:54]), summary(rows[54:])
    require((original["positive"], original["negative"], more["positive"], more["negative"]) == (50, 4, 10, 6),
            "denominators")
    require(original["cloud_calls"] + more["cloud_calls"] <= study.BUDGET[arm], "cloud_budget")
    return dict(arm=arm, original=original, extra=more, groups={k: summary(v) for k, v in groups.items()})


def _read(file):
    return json.loads(file.read_bytes(), object_pairs_hook=distinct_object)


def read_rows(folder):
    files = Path(folder) / "rows"
    names = [key + ".json" for key, *_ in study.trials()]
    require({file.name for file in files.iterdir()} == set(names), "files")
    return [_read(files / name) for name in names]


def replay(folder, arm):
    root = Path(folder)
    rows = read_rows(root)
    require(_read(root / "completed.json") == dict(count=len(rows), unchanged=True), "interrupted")
    require(_read(root / "opened.json")["keys"] == [r["key"] for r in rows], "sequence")
    require(_read(root / "freeze.json")["arm"] == arm, "arm")
    return review(rows, arm)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("arm", choices=ARMS)
    args = parser.parse_args()
    print(json.dumps(replay(args.folder, args.arm), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
