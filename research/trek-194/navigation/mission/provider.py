"""SDD-181. Synchronous v1 adapter. A station must grant the operation before any side effect."""
from pathlib import Path
from threading import RLock
from typing import Protocol

from edge_contracts import mission_order as orders
from edge_contracts.action_intent import vetoed
from edge_contracts.descriptor import binding
from edge_contracts.live_mission import require
from navigation import courier
from navigation.open_floor.journal import Journal

from . import floor, inspection


TOOL_ID = "trek_mission"
WITNESS_ID = "trek.mission-witness"


def tool(port):
    return dict(id=TOOL_ID, version=orders.VERSION, accepts_trace=True, effect="idempotent",
                description="按整句授权逐项巡检或取送，回桩续办并提交独立验收。",
                parameters=dict(orders.PARAMETERS), outcomes=dict(orders.OUTCOMES),
                endpoint=f"http://127.0.0.1:{port}/mission")


def verifier(port):
    return dict(schema_version=1, id=WITNESS_ID, version=orders.VERSION,
                provides=[orders.VERIFY], requires=[], draining=False,
                endpoint=f"http://127.0.0.1:{port}/verify")


class Station(Protocol):
    """Sites check authentication, inventory access and task status independently at admission."""
    def reserve(self, identity: dict, orders: list, index: int) -> inspection.InspectionSite | courier.Site | floor.Site: ...
    def verify(self, identity: dict, order: dict, report: dict) -> bool: ...


def unpack(arguments, skill):
    text = arguments["order"]
    require(not vetoed(text), "action_vetoed")
    clauses = orders.compile_order(text, skill=skill)
    index = int(arguments["contract"].split("/", 1)[0])
    require(clauses and 0 <= index < len(clauses) and arguments == orders.arguments(text, clauses, index),
            "contract_mismatch")
    return clauses, index


class Provider:
    path = "/mission"

    def __init__(self, station: Station, db, *, skill=None):
        self.station = station
        self.db = Path(db)
        self.skill = skill
        self.manifest = None
        self.draining = False
        self.lock = RLock()

    def reply(self, request):
        op = request["operation_id"]
        require(isinstance(op, str) and 0 < len(op) <= 256, "bad_operation")
        with self.lock, Journal(self.db) as log:
            key = "agent/" + orders.digest(op)
            state = log.load(key)
            stamp = orders.digest([request, binding(self.manifest)])
            if state is not None:
                require(state["stamp"] == stamp, "operation_conflict")
                if state.get("result"):
                    return state["result"]
            context = request["trace"]
            require(set(request) == {"operation_id", "version", "arguments", "trace"}
                    and request["version"] == orders.VERSION
                    and all(isinstance(context[k], str) and context[k]
                            for k in ("task_id", "trace_id", "parent_event_id")), "invalid_context")
            task = context["task_id"]
            trace = context["trace_id"]
            if state is None and self.draining:
                return dict(operation_id=op, state="BLOCKED", detail="mission_draining")
            try:
                stages, index = unpack(request["arguments"], self.skill)
                require(op == f"{task}/step/{index+1}", "stage_mismatch")
            except (KeyError, TypeError, ValueError, OSError):
                if state:
                    return dict(operation_id=op, state="RUNNING", detail="previous_binding_required")
                return dict(operation_id=op, state="BLOCKED", detail="mission_not_admitted")
            ident = dict(task_id=task, trace_id=trace, operation_id=op, binding=binding(self.manifest),
                         parent_event_id=context["parent_event_id"], request_id=stamp,
                         arguments_sha256=orders.digest(request["arguments"]))
            order = stages[index]
            if state is None:
                log.apply(key, trace, "bind", dict(stamp=stamp, identity=ident),
                          lambda _: ({"stamp": stamp}, {"bound": True}))
            try:
                site = self.station.reserve(ident, stages, index)
                if order["kind"] == "deliver":
                    outcome = courier.deliver(order["text"], site, log, task_id=task, trace_id=trace,
                                              binding=ident["binding"], operation_id=op)
                    if outcome.get("pending"):
                        return dict(operation_id=op, state="RUNNING", detail="reconcile_original")
                    require(outcome["delivered"], "delivery_unconfirmed")
                    candidate = {"report": outcome["report"]}
                else:
                    run = floor.run if order["kind"] == "floor" else inspection.run
                    candidate = run(site, log, ident, order)
                    if candidate is None:
                        return dict(operation_id=op, state="RUNNING", detail="reconcile_original")
                evidence = dict(candidate, identity=ident, kind=order["kind"], stage=index,
                                contract=request["arguments"]["contract"])
                result = dict(operation_id=op, state="SUCCEEDED", evidence=evidence)
            except (TimeoutError, ConnectionError):
                return dict(operation_id=op, state="RUNNING", detail="reconcile_original")
            except ValueError as exc:
                # A post-issue protocol error is different from a definitive pre-admission refusal.
                key_pending = (courier.Courier(log, task, trace, ident["binding"], op).key
                               if order["kind"] == "deliver" else order["kind"] + "/" + orders.digest(op))
                pending = log.load(key_pending)
                if pending and pending.get("pending"):
                    return dict(operation_id=op, state="RUNNING", detail="reconcile_original")
                result = dict(operation_id=op, state="BLOCKED", detail=str(exc)[:128])
            return log.apply(key, trace, "result", {"digest": orders.digest(result)},
                             lambda old: (dict(old, result=result), result))


class Witness:
    """Independent HTTP service. Reconstruct the expected scope and consult the station owner."""
    path = "/verify"

    def __init__(self, station: Station, *, skill=None):
        self.station = station
        self.skill = skill

    def reply(self, request):
        identity = {k: request[k] for k in ("service", "plugin_id", "plugin_version", "operation_id")}
        ok = False
        try:
            stages, i = unpack(request["arguments"], self.skill)
            evidence = request["evidence"]
            parent = evidence["identity"]
            ok = (request["outcomes"] == orders.OUTCOMES and request["service"] == orders.VERIFY
                  and request["plugin_version"] == orders.VERSION and request["plugin_id"] == WITNESS_ID
                  and request["tool"] == TOOL_ID
                  and parent["arguments_sha256"] == orders.digest(request["arguments"])
                  and request["operation_id"] == f"{request['task_id']}/step/{i+1}"
                  and all(request[k] == parent[k] for k in ("task_id","trace_id","operation_id"))
                  and evidence["contract"] == request["arguments"]["contract"]
                  and type(evidence["stage"]) is int and evidence["stage"] == i
                  and evidence["kind"] == stages[i]["kind"]
                  and self.station.verify(parent, stages[i], evidence["report"]) is True)
        except (KeyError, IndexError, TypeError, ValueError, OSError):
            pass
        return dict(identity, verdict="pass" if ok else "fail",
                    evidence={"station_verified": ok, "digest": orders.digest(request["evidence"])})
