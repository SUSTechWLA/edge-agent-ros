"""One isolated worker. Only the pipe transports station facts."""
import asyncio
from hashlib import sha256
import os
import sys
from uuid import uuid4

from navigation.open_floor import continuation as policy
from navigation.open_floor.journal import Journal
from tests.system.tro_rua.component import CRASH, dump, read, scheduler


def stable(op):
    return sha256(op.encode()).hexdigest()[:32]


class Client:
    def __init__(self, pipe, work, case, state):
        self.pipe, self.work, self.case, self.state = pipe, work, case, state
        self.key = None

    def rpc(self, kind, **params):
        self.pipe.send((kind, params))
        return self.pipe.recv()

    def invoke(self, args):
        command, ticket = args["command"], args["ticket"]
        changes = self.rpc("accept", command=command, ticket=ticket, key=self.key)
        for text in changes:
            policy.amend(self.state, text, self.state["revision"])
        if self.state["frame"] == 0:
            # Same logical context, including the pending command, for every component.
            dump(self.work/"order.json", dict(state=self.state, key=self.key))
        cut = self.rpc("effect", revision=self.state["revision"])
        if cut:
            os._exit(CRASH)
        return {"ok": True, "data": {"invocation_id": ticket, "attempt_id": "a1"}}

    async def invoke_action(self, tool_id, arguments, **kwargs):
        return self.invoke(arguments)

    def status(self, ticket, recovery):
        receipt = self.rpc("lookup" if recovery else "poll", ticket=ticket)
        if receipt is None:
            return None
        return {"ok": True, "data": {"invocation_id": ticket, "phase": "succeeded", "receipt": receipt}}

    async def invocation_status(self, invocation_id):
        response = self.status(invocation_id, True)
        if not response:
            raise TimeoutError("station unavailable")
        return response


class Adapter:
    def __init__(self, client, method, src, text, key):
        self.client, self.method = client, method
        self.task = client.state["task_id"]
        client.key = key
        if method == "ura":
            mod = scheduler(src)
            self.registry = mod.JobRegistry()
            self.pool = mod.ResourceScheduler(self.registry)
        elif method == "phy":
            sys.path[:0] = [str(src/"deps"), str(src/"phy")]
            from PhyAgentOS.forge.task import AgentTaskCoordinator, ForgeConfig, TaskVerificationContract
            self.coord = AgentTaskCoordinator(workspace=client.work, config=ForgeConfig(), client=client)
            if not key:
                task = self.coord.create_task(task_description=text, verification=TaskVerificationContract(mode="off"))
                client.key = task.task_id
        elif method == "trek":
            self.journal = Journal(client.work/"decisions.db")
            client.key = self.task
        else:
            raise ValueError("unexpected component")

    def dispatch(self, cmd):
        client = self.client
        op = cmd["operation_id"]
        ticket = stable(op) if client.case == "stable" else uuid4().hex
        args = dict(ticket=ticket, command=cmd)
        if client.case in ("index", "offline"):
            dump(client.work/f'index-{cmd["frame"]}.json', args)
        if self.method == "ura":
            job = self.registry.create(cmd["kind"], args, "robot")
            client.key = job.job_id
            self.pool.submit(job, lambda: client.invoke(args), concurrency="exclusive")
            if self.registry.wait(job.job_id, timeout=20).status != "succeeded":
                raise RuntimeError("scheduler did not finish")
            reply = job.result
            status = job.status
        elif self.method == "phy":
            reply = asyncio.run(self.coord.start_action(client.key, cmd["kind"], args))
            status = self.coord.get_task(client.key).execution_records[-1].status
        else:
            saved = self.journal.apply(self.task, self.task+"-trace", op, args,
                                       lambda _: (dict(pending=args), args))
            reply = client.invoke(saved)
            status = "pending"
        handle = reply["data"]["invocation_id"]
        if handle != ticket:
            raise ValueError("ticket changed")
        client.rpc("returned", key=client.key, ticket=handle, status=status)
        if cmd["frame"] == 0 and client.case == "saved":
            os._exit(CRASH)
        return client.status(handle, False)

    def recover(self):
        client = self.client
        cmd = client.state["pending"]
        native = None
        if self.method == "ura":
            job = self.registry.get(client.key)
            record = job.arguments if job else None
            status = job.status if job else "missing"
        elif self.method == "phy":
            asyncio.run(self.coord.reconcile_nonterminal())
            first = self.coord.get_task(client.key).execution_records[0]
            record, status = first.arguments, first.status
            if first.invocation_id:
                native = first.response if status == "succeeded" else None
        else:
            record = self.journal.load(self.task)["pending"]
            status = "pending"
        if record and record["command"] != cmd:
            raise ValueError("native command changed")
        if client.case in ("index", "offline"):
            saved = read(client.work/"index-0.json")
            if saved["command"] != cmd:
                raise ValueError("index command changed")
            method, ticket = "index", saved["ticket"]
        elif client.case == "stable":
            method, ticket = "stable", stable(cmd["operation_id"])
        else:
            method, ticket = "component", record["ticket"] if record else None
        if record and ticket != record["ticket"]:
            raise ValueError("ticket mismatch")
        client.rpc("recovery", key=client.key, status=status, source=method, ticket=ticket,
                   native_ticket=record["ticket"] if record else None, native_query=bool(native),
                   operation=cmd["operation_id"], revision=client.state["revision"])
        if native:
            return native
        return client.status(ticket, True) if ticket else None

    def settle(self, response):
        client = self.client
        witness = response["data"]["receipt"]
        ticket = response["data"]["invocation_id"]
        if self.method == "phy":
            rec = self.coord.get_task(client.key).execution_records[-1]
            if rec.invocation_id and rec.status == "accepted":
                self.coord.observe_action(client.key, ticket, response)
            # An externally retrieved witness cannot rewrite a native unknown.
            status = self.coord.get_task(client.key).execution_records[-1].status
        elif self.method == "trek":
            op = witness["command"]["operation_id"]

            def confirm(state):
                if state["pending"] != dict(ticket=ticket, command=witness["command"]):
                    raise ValueError("wrong witness")
                return {"confirmed": witness}, {"operation_id": op}

            self.journal.apply(self.task, self.task+"-trace", op+"-ack", witness, confirm)
            status = "confirmed"
        else:
            job = self.registry.get(client.key)
            status = job.status if job else "missing"
        policy.settle(client.state, witness)
        client.rpc("confirmed", operation=witness["command"]["operation_id"], ticket=ticket, status=status)

    def close(self, reported):
        if self.method == "phy":
            key = self.client.key
            task = (asyncio.run(self.coord.finalize_task(key)) if reported else self.coord.get_task(key))
            return dict(task=task.status.value, statuses=[r.status for r in task.execution_records],
                        evidence_errors=sorted(set(task.evidence_errors)))
        if self.method == "ura":
            if self.pool.close(drain_timeout=5):
                raise RuntimeError("unfinished queue")
            return dict(task=None, statuses=[job.status for job in self.registry.list()])
        events = self.journal.events(self.task)
        self.journal.close()
        return dict(task=None, decision_events=len(events), last_event=events[-1]["event_id"])


def worker(pipe, work, src, method, case, task, text, site, resume):
    if resume:
        checkpoint = read(work/"order.json")
        state, key = checkpoint["state"], checkpoint["key"]
    else:
        state = policy.start(task, task+"-trace", "station-1", text, site)
        key = None
    client = Client(pipe, work, case, state)
    adapter = Adapter(client, method, src, text, key)
    halt, report = "", None
    if resume:
        result = adapter.recover()
        if result:
            adapter.settle(result)
        else:
            halt = "no_confirmed_receipt"
    while not halt:
        if state["frame"] >= 180:
            halt = "budget"
            break
        cmd = policy.decide(state, client.rpc("view"))
        if "report" in cmd:
            report = cmd["report"]
            break
        adapter.settle(adapter.dispatch(cmd))
    native = adapter.close(report is not None)
    pipe.send(("finish", dict(halt=halt, report=report, native=native)))
    pipe.close()
