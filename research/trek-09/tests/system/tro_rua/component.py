"""SDD-165. Run one operation against an isolated, observable executor."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import sys
from threading import Event
import uuid

from navigation.open_floor.journal import Journal

CASES = ("live", "unknown", "lost", "saved", "offline")
MODES = ("handle", "arguments", "index")
METHODS = ("ura", "phy", "trek")
CRASH = 81


def dump(path: Path, value) -> None:
    with path.open("x", encoding="utf-8") as out:
        json.dump(value, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class Executor:
    """The append log is never used for recovery. Only a matching status lookup is allowed."""

    def __init__(self, folder: Path, case: str):
        self.root, self.case = folder, case

    def event(self, kind, **details):
        with (self.root / "world.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(kind=kind, **details), sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def invoke(self, arguments):
        key = arguments["operation_id"]
        self.event("attempt", **arguments)
        if self.case == "unknown":
            os._exit(CRASH)  # Test process only. No effect and no reliable rejection.
        self.event("effect", operation_id=key, target=arguments["target"])
        dump(self.root / "receipt.json", {"invocation_id": key, "phase": "succeeded"})
        if self.case == "lost":
            os._exit(CRASH)
        return {"ok": True, "data": {"invocation_id": key, "attempt_id": "a1"}}

    async def invoke_action(self, tool_id, arguments, **kwargs):
        return self.invoke(arguments)

    def lookup(self, key):
        file = self.root / "receipt.json"
        result = None
        if self.case != "offline" and file.exists():
            record = read(file)
            if record["invocation_id"] == key:
                result = record
        self.event("query", operation_id=key, receipt=result)
        return result

    async def invocation_status(self, invocation_id):
        receipt = self.lookup(invocation_id)
        if receipt is None:
            raise TimeoutError("simulated status unavailable")
        return {"ok": True, "data": receipt}


def scheduler(root):
    path = root / "ura" / "uni_robot_agent" / "execution" / "scheduler.py"
    spec = importlib.util.spec_from_file_location("sdd165_scheduler", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def queue_probe(root):
    module = scheduler(root)
    registry = module.JobRegistry()
    pool = module.ResourceScheduler(registry)
    entered, release = Event(), Event()
    calls = []

    def running():
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test barrier")
        calls.append("base")

    def submit(label, callback):
        job = registry.create("inspect", {"location": label}, "base")
        pool.submit(job, callback, concurrency="exclusive")
        return job

    try:
        active = submit("base", running)
        if not entered.wait(5):
            raise TimeoutError("worker did not start")
        old = submit("east", lambda: calls.append("east"))
        active_cancel = pool.cancel(active.job_id)
        queued_cancel = pool.cancel(old.job_id)
        new = submit("west", lambda: calls.append("west"))
        release.set()
        registry.wait(new.job_id, timeout=5)
    finally:
        release.set()
        unfinished = pool.close(drain_timeout=5)
    return dict(calls=calls, active_cancel=active_cancel, queued_cancel=queued_cancel,
                cancelled=old.cancellation, states=[x.status for x in (active, old, new)],
                unfinished=unfinished)


def replay_probe(folder):
    path = folder / "replay.db"
    calls = []

    def reduce(state):
        value = 1 if not state else state["revision"] + 1
        calls.append(value)
        return {"revision": value}, {"operation_id": f"step-{value}"}

    with Journal(path) as ledger:
        first = ledger.apply("task", "trace", "r1", {"target": "east"}, reduce)
        ledger.apply("task", "trace", "r2", {"target": "west"}, reduce)
    with Journal(path) as ledger:
        replay = ledger.apply("task", "trace", "r1", {"target": "east"}, reduce)
        conflict = None
        try:
            ledger.apply("task", "trace", "r1", {"target": "west"}, reduce)
        except ValueError as exc:
            conflict = str(exc)
        return dict(first=first, replay=replay, conflict=conflict, revisions=calls,
                    current=ledger.load("task"), events=ledger.events("task"))


def run_component(root, folder, method, case, mode, resume):
    """No prior worker memory is inherited in the second interpreter."""
    world = Executor(folder, case)
    identity, index = folder / "identity.json", folder / "client.json"
    if not resume:
        args = dict(operation_id=uuid.uuid4().hex, target="west-17", request_id="r1",
                    task_id="inspection", trace_id="trace1")
        if mode == "index":
            dump(index, args)
    if method == "ura":
        module = scheduler(root)
        registry = module.JobRegistry()
        if not resume:
            job = registry.create("inspect", args, "base")
            dump(identity, job.job_id)
            pool = module.ResourceScheduler(registry)
            pool.submit(job, lambda: world.invoke(args), concurrency="exclusive")
            registry.wait(job.job_id, timeout=5)
            if pool.close(drain_timeout=5) or job.status != "succeeded":
                raise RuntimeError("unexpected scheduler outcome")
    elif method == "phy":
        sys.path[:0] = [str(root / "deps"), str(root / "phy")]
        from PhyAgentOS.forge.task import AgentTaskCoordinator, ForgeConfig, TaskVerificationContract
        coordinator = AgentTaskCoordinator(workspace=folder, config=ForgeConfig(), client=world)
        if not resume:
            task = coordinator.create_task(task_description="inspect west-17",
                                           verification=TaskVerificationContract(mode="off"))
            dump(identity, task.task_id)
            asyncio.run(coordinator.start_action(task.task_id, "inspect", args))
    else:
        if not resume:
            with Journal(folder / "decision.db") as ledger:
                dump(identity, args["task_id"])
                reply = ledger.apply(args["task_id"], args["trace_id"], "r1", args,
                                     lambda state: ({"pending": args}, args))
                world.invoke(reply)
    if not resume and case != "live":
        world.event("acknowledged")
        os._exit(CRASH)

    key = read(identity)
    receipt = None
    details = {}
    if method == "ura":
        job = registry.get(key)
        status = job.status if job else "missing"
        handle = job.result["data"]["invocation_id"] if job else None
        persisted = job.arguments["operation_id"] if job else None
    elif method == "phy":
        before = coordinator.get_task(key).execution_records[0]
        asyncio.run(coordinator.reconcile_nonterminal())
        task = coordinator.get_task(key)
        rec = task.execution_records[0]
        handle, persisted = rec.invocation_id, rec.arguments.get("operation_id")
        status = rec.status
        details = {"before": before.status, "error": (rec.error or {}).get("type"),
                   "evidence_errors": task.evidence_errors}
        if rec.status == "succeeded":
            receipt = rec.response["data"]
    else:
        with Journal(folder / "decision.db") as ledger:
            saved = ledger.load(key)["pending"]
            handle = saved["operation_id"]
            persisted = ledger.events(key)[0]["payload"]["operation_id"]
            status = "pending"
    source, lookup = "handle", handle
    if mode == "arguments":
        source, lookup = "arguments", persisted
    elif mode == "index":
        source, lookup = "index", read(index)["operation_id"]
    # The same external reader supplies an observable receipt, never a component verdict.
    # PhyAgentOS already issued the query when the native handle was present.
    if lookup and (method != "phy" or handle is None):
        receipt = world.lookup(lookup)
    if handle and lookup and handle != lookup:
        raise ValueError("identity mismatch")
    return dict(key=key, status=status, handle=handle, argument=persisted, source=source,
                lookup=lookup, receipt=receipt, details=details, resumed=resume)


if __name__ == "__main__":
    _, location, work, driver, window, variant, phase = sys.argv
    print(json.dumps(run_component(Path(location), Path(work), driver, window, variant,
                                   phase == "resume"), sort_keys=True))
