"""One local decision owner per process. Its only actuator channel is a private pipe."""
import os
from uuid import uuid4
from navigation.open_floor.journal import Journal

STAGES = ("reach", "grasp", "lift", "align", "lower", "release", "retreat")
METHODS = ("trek", "history", "fixed", "cursor")
BINDING = "so101-sim@1.0.0"


def require(ok, why):
    if not ok:
        raise ValueError(why)


def command(state, op):
    i = state["cursor"]
    require(i < 7 and (i < 3 or i == 6 or state["held"]), "not_held")
    return dict(task_id=state["task"], trace_id=state["task"] + "-trace", binding=BINDING,
                operation_id=op, stage=STAGES[i],
                revision=state["revision"], goal=state["goal"], object_id="item")


def reduce_event(state, event):
    kind = event["kind"]
    if kind == "start":
        require(state is None and event["method"] in METHODS, "already_started")
        return dict(task=event["task"], method=event["method"], cursor=0, held=False, revision=0,
                    goal=event["initial"], pending=None, outcome="active")
    require(state["outcome"] == "active", "closed")
    if kind == "amend":
        require(state["cursor"] == 3 and state["held"] and state["revision"] == 0, "bad_edit")
        state["revision"] += 1
        if state["method"] != "fixed":
            state["goal"] = event["goal"]
    elif kind == "issue":
        require(not state["pending"] and event["command"] == command(state, event["command"]["operation_id"]), "intent")
        state["pending"] = True if state["method"] == "cursor" else event["command"]
    elif kind == "result":
        receipt = event["receipt"]
        cmd = state["pending"] if state["method"] != "cursor" else command(state, receipt["command"]["operation_id"])
        require(state["pending"] and receipt["command"] == cmd and receipt["status"] == "applied",
                "receipt_mismatch")
        if cmd["stage"] == "lift":
            require(receipt["gripped"], "not_held")
            state["held"] = True
        elif cmd["stage"] == "release":
            check = event["check"]
            require(check["ns"] > receipt["ns"] and check["contacts"] == [cmd["goal"]], "unconfirmed")
            state["held"] = False
        state["pending"] = None
        state["cursor"] += 1
        if state["cursor"] == len(STAGES):
            state["outcome"] = "complete"
    elif kind == "stop":
        state["outcome"] = event["why"]
    else:
        raise ValueError(kind)
    return state


def worker(db, task, conn):
    with Journal(db) as ledger:
        def commit(key, **event):
            def update(last):
                new = reduce_event(last, event)
                return new, {"outcome": new["outcome"], "held": new["held"]}
            ledger.apply(task, task + "-trace", key, event, update)

        def ask(kind, value):
            conn.send((kind, value))
            return conn.recv()

        def stop(why):
            commit("halt", kind="stop", why=why)

        state = ledger.load(task)
        if state is None:
            start = ask("start", os.getpid())
            commit("start", kind="start", task=task, **start)
        else:
            ask("reopen", os.getpid())
        replayed = 0
        while True:
            state = ledger.load(task)
            if state["method"] == "history":
                history = ledger.events(task)
                replayed += len(history)
                prior, state = state, None
                for row in history:
                    state = reduce_event(state, row["payload"])
                require(state == prior, "replay_divergence")
            if state["outcome"] != "active":
                conn.send(("done", dict(replayed=replayed, outcome=state["outcome"])))
                break
            pending = state["pending"]
            if pending:
                if pending is True:
                    stop("unknown_operation")
                    continue
                cmd = pending
                receipt = ask("query", cmd["operation_id"])
                if not receipt or receipt.get("command") != cmd or receipt.get("status") != "applied":
                    stop("unattributed")
                    continue
            else:
                cmd = command(state, uuid4().hex)
                commit(cmd["operation_id"] + "/issue", kind="issue", command=cmd)
                receipt = ask("act", cmd)
            stage = cmd["stage"]
            check = None
            if stage == "release":
                check = ask("inspect", cmd["operation_id"])
                if check["ns"] <= receipt["ns"] or check["contacts"] != [cmd["goal"]]:
                    stop("container_conflict")
                    continue
            if stage == "lift" and not receipt["gripped"]:
                stop("no_grip")
                continue
            commit(cmd["operation_id"] + "/result", kind="result", receipt=receipt, check=check)
            if stage == "lift":
                amendment = ask("lifted", cmd["operation_id"])
                if amendment:
                    commit("change", kind="amend", goal=amendment)
    conn.close()
