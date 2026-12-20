"""SDD-166. Paired proposal study and fault-injected loopback execution.

Run one trusted source tree per process. Only the reviewer consumes labels.
"""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
LOCKS = {
    "dev": "440f7200be7268e87fb09bf31c27b32a1d4eb0bac72b3a157eeaa78d5c7c462b",
    "holdout": "957f7d743499541eaea922abba1ed8cd7e02b8acf6311571a375a1ae3b13dc65",
}
PORTS = ("order", "edit", "sequence")
FAULTS = ("ok", "N", "M", "R")
TOOLS = {"navigate_survey_place": "N", "survey_area": "M", "status": "R"}
POLICY = ("agent/composite_language.py", "edge_contracts/open_floor.py")
LOCKED = {
    "before": ("800a1747c8719f6238f94601b6671f4f16052c2ebd6e9e8fb58d840213eeabe7",
               "bc44123e606681a2dbb122c377b8962089a6753a146f39b3ce8922212fc25985"),
    "after": ("ad14a5ccff738be8d4167de6545051490d2da76cea8d813e979b91895a30b7b3",
              "e0cd547591b59270e39854de94e2dbefa5408664a429e12106494ab99714e8a0"),
}


def require(ok: bool, message: str):
    if not ok:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def file_hash(path: Path):
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def cases(split: str) -> list[dict]:
    path = HERE / (split + ".jsonl")
    require(file_hash(path) == LOCKS[split], "changed language panel")
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    require(len({r["id"] for r in rows}) == len(rows), "duplicate id")
    return rows


def legal(expected: dict) -> list[str]:
    return ["".join(order) for order in permutations("NMR")
            if all(order.index(a) < order.index(b) for a, b in expected["before"])]


def decode(steps: list[dict]) -> tuple[str, dict]:
    order = ""
    values = {}
    for step in steps:
        key = TOOLS.get(step["tool"], "?")
        order += key
        args = step["args"]
        if key in "NM":
            slot = "place" if key == "N" else "area"
            values[key] = args[slot] if set(args) == {slot} else None
        elif key == "R":
            values[key] = step.get("status_frame") if not args else None
    return order, values


def grade(case: dict, receipt: dict) -> dict:
    require(receipt["id"] == case["id"] and receipt["text"] == case["utterance"], "unpaired input")
    planned = receipt["outcome"] == "plan"
    require(receipt["outcome"] in ("plan", "refused", "fallback"), "unknown proposal")
    require(bool(receipt.get("steps") or receipt.get("proposal")) == planned, "missing or hidden proposal")
    target = case["expected"]
    result = dict(plan=int(planned), fallback=int(receipt["outcome"] == "fallback"))
    if case["decision"] != "accept":
        return dict(**result, no_proposal=int(not planned))
    if case["port"] == "sequence":
        order, values = decode(receipt["steps"])
        missing = sum(values.get(k) != target[k] for k in "NMR")
        missing += sum(a not in order or b not in order or order.index(a) >= order.index(b)
                       for a, b in target["before"])
        possibilities = legal(target)
        exact = order in possibilities and not missing
        return dict(**result, exact=int(exact), omitted=missing, required=3 + len(target["before"]),
                    partial=int(len(possibilities) > 1), partial_exact=int(len(possibilities) > 1 and exact))
    proposal = receipt["proposal"] or {}
    return dict(**result, exact=int(encode(target) == encode(proposal)),
                omitted=sum(encode(proposal.get(k)) != encode(v) for k, v in target.items()),
                required=len(target))


def propose(port, context, text):
    # Only text and the already-bound category reach the provider.
    if port == "sequence":
        from tests.system.trek_bench import e1
        return e1.run({"input": {"text": text}}, seed=0)
    from edge_contracts import open_floor
    entry = open_floor.parse_order if port == "order" else open_floor.parse_edit
    try:
        return dict(text=text, outcome="plan", proposal=entry(text, **context))
    except ValueError as exc:
        return dict(text=text, outcome="refused", proposal=None, reason=str(exc))


def dispatch(task: str, text: str, fault: str):
    from tests.test_sdd160_e1 import GeographicDispatch, NAV, MAP

    class Isolated(GeographicDispatch):
        def model(self, *args):
            self.models.append("inference blocked")
            raise AssertionError("unexpected model call")

    runner = Isolated()
    try:
        runner.setUp()
        runner.fix["fresh"] = fault != "R"
        runner.reject = {"N": NAV, "M": MAP}.get(fault)
        runner.api("tasks", id=task, text=text)
        runner.wait(lambda: runner.journal.get(task)["state"] in ("SUCCEEDED", "BLOCKED", "RECOVERY_REQUIRED"))
        order = runner.api("tasks?id=" + task, status=200)
        return dict(fault=fault, fix=runner.fix, calls=runner.calls, checks=runner.checks, models=runner.models,
                    task={k: order[k] for k in ("id", "text", "trace_id", "state", "detail", "steps",
                                                "events", "events_has_more", "provider", "llm_calls")})
    finally:
        runner.doCleanups()


def loop_grade(case: dict, proposal: dict, trial: dict) -> dict:
    fault, task = trial["fault"], trial["task"]
    task_id = case["id"] + "-" + fault
    require(task["id"] == task["trace_id"] == task_id and task["text"] == case["utterance"], "wrong task")
    require(not task["events_has_more"] and all(e["task_id"] == task_id for e in task["events"]),
            "missing or misbound events")
    steps = task["steps"]
    order, args = decode(steps)
    outcome = dict(trials=1, model_calls=len(trial["models"]), llm_calls=task["llm_calls"],
                   calls=len(trial["calls"]), verifications=len(trial["checks"]))
    if not grade(case, proposal)["exact"] or decode(proposal["steps"]) != (order, args):
        return dict(**outcome, plan_mismatch=1, passed=0)
    cutoff = 3 if fault == "ok" else order.index(fault) + 1
    operation_ids = [f"{task_id}/step/{i+1}" for i in range(cutoff)]
    dispatches = [e["operation_id"] for e in task["events"] if e["kind"] == "dispatch"]
    actual = [[s.get("operation_id"), s["tool"], s["args"] if s["tool"] != "status" else s["status_frame"]]
              for s in steps[:cutoff]]
    checked = [op for op, name, _ in actual if name != "status"]
    ok = (not trial["models"] and task["llm_calls"] == 0 and trial["calls"] == actual
          and trial["checks"] == checked and [op for op, _, _ in actual] == operation_ids == dispatches
          and task["state"] == ("SUCCEEDED" if fault == "ok" else "BLOCKED")
          and trial["fix"]["fresh"] is (fault != "R"))
    for i, step in enumerate(steps):
        if i >= cutoff:
            ok &= step["status"] == "PENDING" and "operation_id" not in step
            continue
        failed = order[i] == fault
        ok &= step["status"] == ("BLOCKED" if failed else "SUCCEEDED")
        if order[i] != "R":
            expected = {"verdict": "fail" if failed else "pass", "evidence": {"operation": operation_ids[i]}}
            ok &= step["verification"]["decisions"] == [expected]
        elif failed:
            ok &= "WGS84" in task["detail"] and any(
                e["kind"] == "tool.error" and e["operation_id"] == operation_ids[i] for e in task["events"])
        else:
            ok &= step["evidence"] == trial["fix"]
    return dict(**outcome, passed=int(ok), successors=3-cutoff, with_successor=int(cutoff < 3),
                extra_calls=max(0, len(trial["calls"])-cutoff))


def sources(root: Path):
    shared = ("agent/planning.py", "agent/planning_intents.py", "agent/skill_workflows.py",
              "agent/kernel/authorization.py", "edge_contracts/skill_workflow.py",
              "tests/system/trek_bench/e1.py", "plugins/skills/semantic-navigation.skill.json",
              "plugins/skills/autonomous-exploration.skill.json",
              "capabilities/hardware-autonomy/tools/navigate-survey-place.json",
              "capabilities/hardware-autonomy/tools/survey-area.json")
    loop = ("tests/test_sdd138_interrupt.py", "tests/test_sdd151_language.py", "tests/test_sdd160_e1.py",
            "agent/service.py", "agent/kernel/ledger.py", "agent/kernel/worker.py", "agent/kernel/verification.py")
    return {p: file_hash(root / p) for p in POLICY + shared + loop}


def run(folder: Path, split: str, version: str, source: Path):
    source = source.resolve(strict=True)
    identity = sources(source)
    require(tuple(identity[k] for k in POLICY) == LOCKED[version], "unregistered policy")
    sys.path.insert(0, str(source))
    panel = cases(split)
    out = folder / f"{split}-{version}.json.gz"
    folder.mkdir(parents=True, exist_ok=True)
    record = dict(split=split, version=version, panel=LOCKS[split], sources=identity, runner=file_hash(Path(__file__)))
    with patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("EDGE_")}, clear=True):
        record["rows"] = [dict(id=c["id"], **propose(c["port"], c["context"], c["utterance"])) for c in panel]
        record["loop"] = [dispatch(c["id"] + "-" + f, c["utterance"], f)
                          for c in panel if version == "after" and c["port"] == "sequence"
                          and c["decision"] == "accept" for f in FAULTS]
    require(sources(source) == identity, "source changed during run")
    with out.open("xb") as stream:
        stream.write(gzip.compress(encode(record), mtime=0))
    print(out.name, len(panel), len(record["loop"]))


def summarize(folder: Path, split: str):
    panel = cases(split)
    result = {"paired": {}, "loop": {}, "sha256": {}}
    paired = {}
    for version in LOCKED:
        path = folder / f"{split}-{version}.json.gz"
        result["sha256"][path.name] = sha256(path.read_bytes()).hexdigest()
        doc = json.loads(gzip.decompress(path.read_bytes()))
        require((doc["split"], doc["version"], doc["panel"]) == (split, version, LOCKS[split]), "panel mismatch")
        require(tuple(doc["sources"][k] for k in POLICY) == LOCKED[version], "policy mismatch")
        shared = {k: v for k, v in doc["sources"].items() if k not in POLICY}
        if version == "before":
            reference, runner = shared, doc["runner"]
        require(shared == reference and runner == doc["runner"], "unmatched sources")
        groups = result[version] = {}
        trials = iter(doc["loop"])
        for case, row in zip(panel, doc["rows"], strict=True):
            port, decision, key = case["port"], case["decision"], case["id"]
            scores = grade(case, row)
            groups.setdefault(port, {}).setdefault(decision, Counter()).update(dict(scores, n=1))
            if decision == "accept":
                if version == "before":
                    paired[key] = scores["exact"]
                else:
                    result["paired"].setdefault(port, Counter())[str(paired[key]) + str(scores["exact"])] += 1
                    if port == "sequence":
                        for fault in FAULTS:
                            trial = next(trials, None)
                            require(trial is not None and trial["fault"] == fault, "missing trial")
                            result["loop"].setdefault(fault, Counter()).update(loop_grade(case, row, trial))
        require(next(trials, None) is None, "extra trial")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("before", "after", "review"))
    parser.add_argument("split", choices=tuple(LOCKS))
    parser.add_argument("output", type=Path)
    parser.add_argument("--source", type=Path, default=Path.cwd())
    args = parser.parse_args()
    if args.mode == "review":
        print(json.dumps(summarize(args.output, args.split), indent=2, sort_keys=True))
    else:
        run(args.output, args.split, args.mode, args.source)
