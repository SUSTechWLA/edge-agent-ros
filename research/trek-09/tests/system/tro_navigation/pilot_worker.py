"""Dedicated decision process for the Wiki06 pilot. No simulator or truth imports."""
import json
import os
import sys
from unittest.mock import patch

from edge_contracts.open_floor import parse_edit, parse_order
from exploration.survey_strategy import frontier
from navigation.open_floor import policy
from navigation.open_floor.journal import Journal


def pipe_write(obj):
    stream = sys.stdout.buffer
    stream.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()+b"\n")
    stream.flush()


def replay_remaining(history):
    """Reconstruct the inspection agenda from all input facts; geometry is shared."""
    doors, visited, excluded = {}, set(), set()
    priority = None
    for request in history:
        if request["kind"] == "start":
            category = parse_order(request["text"])["category"]
        elif request["kind"] == "edit":
            if request.get("receipt"):
                visited.add(request["receipt"]["entity_id"])
            for message in request["edits"]:
                update = parse_edit(message, category=category)
                if update["kind"] == "exclude":
                    excluded.add(update["zone"])
                elif update["kind"] == "prioritize":
                    priority = update["zone"]
        else:
            for d in request["observation"]["doors"]:
                doors[d["entity_id"]] = d
            receipt = request["receipt"]
            if receipt and "entity_id" in receipt:
                visited.add(receipt["entity_id"])
    return ([d for k, d in doors.items() if k not in visited and d["category"] == category
             and d["zone"] not in excluded], priority)


def serve(path, task, method):
    trace = "t-"+task
    volatile = None
    with Journal(path) as log:
        current = log.load(task)
        history = [event["payload"] for event in log.events(task)] if method == "history_replan" else []
        if current is None:
            pipe_write({"ready": True})
        else:
            s = current["order"]
            pipe_write(dict(pending=(s["pending"] or {}).get("operation_id"),
                            frame=s["frame"], checked=sorted(s["visits"]), revision=s["revision"]))
        for line in sys.stdin.buffer:
            request = json.loads(line)
            kind = request["kind"]
            if method == "history_replan":
                history.append(request)

            def reduce(state):
                nonlocal volatile
                if kind == "start":
                    return dict(order=policy.start(task, trace, "pilot", request["text"]), queued=[]), {}
                s = state["order"]
                if method == "cursor_only":
                    s["pending"] = volatile
                if kind == "edit":
                    if request.get("receipt"):
                        policy.acknowledge(s, request["receipt"])
                    state["queued"] = sorted(s["doors"].keys() - s["visits"].keys())
                    for text in request["edits"]:
                        if policy.dialogue(s, s["revision"], text) != "revised":
                            raise ValueError("edit_not_applied")
                    reply = dict(revision=s["revision"], checked=sorted(s["visits"]))
                else:
                    if request["receipt"]:
                        policy.acknowledge(s, request["receipt"])
                    if method == "history_replan":
                        agenda, s["priority"] = replay_remaining(history)
                        with patch.object(policy, "remaining", lambda _: agenda):
                            policy.issue(s, request["observation"], frontier)
                    elif method == "queue_only":
                        # Restrict the same ranking and eligibility edits to the visible queue.
                        # Visits and reporting always use the physical, unmodified door identity.
                        def queued(order):
                            todo = []
                            for key, d in order["doors"].items():
                                if key in order["visits"] or d["category"] != order["order"]["category"]:
                                    continue
                                if key not in state["queued"]:
                                    todo.append(dict(d, zone="unprioritized"))
                                elif d["zone"] not in order["excluded"]:
                                    todo.append(d)
                            return todo
                        with patch.object(policy, "remaining", queued):
                            policy.issue(s, request["observation"], frontier)
                    else:
                        policy.issue(s, request["observation"], frontier)
                    reply = dict(status=s["status"], report=s.get("report"))
                if method == "cursor_only":
                    volatile, s["pending"] = s["pending"], None
                elif kind == "step":
                    reply["command"] = s["pending"]
                return state, reply

            reply = log.apply(task, trace, request["request_id"], request, reduce)
            if method == "cursor_only" and kind == "step":
                # Deliberately omit unresolved identity from the checkpoint and event reply.
                reply["command"] = volatile
            pipe_write(reply)


if __name__ == "__main__":
    os.environ["EDGE_DISABLE_NATIVE_GRID"] = "1"
    serve(*sys.argv[1:])
