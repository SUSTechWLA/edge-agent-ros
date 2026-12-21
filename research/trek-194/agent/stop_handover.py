"""SDD-185. Local simulation only. Notify the bound owner; never dispatch motion or sign off a task."""
import json
import os
from pathlib import Path
import re
from time import monotonic_ns
from urllib.parse import urlsplit

from edge_contracts.duplex_retarget import NAVIGATION
from edge_contracts.service_directory import PluginUnavailable, ServiceSnapshot
from edge_contracts.skill_workflow import canonical_digest

if __package__:
    from . import runtime_plugins
else:
    import runtime_plugins


VERSION = "1.0.0"
_NS = 2_000_000_000
_EVENT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9./_-]{0,127}")
_MESSAGE = {
    "unavailable": "未通过原操作或模拟站点绑定检查，未确认停稳。",
    "unknown": "模拟站点告警结果待核实，未确认停稳。",
    "accepted": "模拟控制方已受理原操作告警，未确认停稳。",
    "stopped": "模拟站点已独立见证原操作在采样时停稳。",
}


def _check(condition):
    if not condition:
        raise ValueError("stop_handover_unconfirmed")


def _pins(nav):
    snapshot = ServiceSnapshot(Path(os.environ["EDGE_PLUGIN_DIR"]) / "runtime")
    control, witness = snapshot.pin("stop.alert"), snapshot.pin("verify.stopped")
    ports = set()
    for pin, path in ((control, "stop-alert"), (witness, "stop-witness")):
        url = urlsplit(pin["endpoint"])
        _check(pin["plugin_version"] == VERSION and url.port
               and pin["endpoint"] == f"http://127.0.0.1:{url.port}/{path}")
        ports.add(url.port)
    grant = canonical_digest([VERSION, nav, control["binding"], witness["binding"]])
    _check(len(ports) == 2 and control["plugin_id"] != witness["plugin_id"]
           and grant == os.environ.get("EDGE_STOP_HANDOVER"))
    return control, witness, grant


def _step(task, req):
    seq = task["sequence"]
    i = task["cursor"]
    step = task["steps"][i]
    _check(task["state"] in ("RUNNING", "WAITING") and task["trace_id"] == req["trace_id"]
           and i == seq["active"] == req["active"] == step["sequence_stage"]
           and seq["revision"] == req["revision"] and step["tool"] == NAVIGATION
           and step["status"] == "RUNNING" and step["operation_id"] == f"{task['id']}/step/{i+1}"
           and step["route_scope"] == seq["route_binding"]["scope_sha256"]
           and re.fullmatch("[a-f0-9]{64}", step["binding"]))
    return step["operation_id"], step["binding"]


def _reserve(journal, req, fresh, operation, nav, grant):
    # A bounded, complete suffix since dispatch is mandatory. If it was truncated,
    # absence of a previous intent is indeterminate. Never recreate that intent.
    with journal.lock:
        task = journal.get(req["id"])
        _check(_step(task, req) == (operation, nav))
        rows, _ = journal.event_page(task["id"], limit=500)
        dispatch = dialogue = prior = receipt = None
        for row in rows:
            if row["operation_id"] != operation:
                continue
            if row["kind"] == "dispatch":
                dispatch = row["event_id"]
            elif row["kind"] == "dialogue":
                payload = json.loads(row["payload"])
                if payload.get("request_id") == req["request_id"]:
                    _check(dispatch and payload["request_sha256"] == canonical_digest(req))
                    dialogue = row["event_id"]
            elif row["kind"] == "stop.intent":
                _check(dispatch and prior is None)
                prior = json.loads(row["payload"])["trace"]["alert"]
            elif row["kind"] == "stop.accepted":
                digest = json.loads(row["payload"])["trace"]["handover"]["receipt_sha256"]
                _check(prior and receipt in (None, digest))
                receipt = digest
        _check(dialogue)
        if prior:
            _check(prior["grant"] == grant and prior["dispatch_event_id"] == dispatch
                   and prior["trace_id"] == task["trace_id"] and prior["operation_id"] == operation)
            return prior, False, receipt
        _check(fresh)
        alert = dict(task_id=task["id"], trace_id=task["trace_id"], request_id=req["request_id"],
                     operation_id=operation, navigation_binding=nav, grant=grant, issued_ns=monotonic_ns(),
                     parent_event_id=dialogue, dispatch_event_id=dispatch)
        journal.exchange_event(task, "stop.intent", {"alert": alert}, operation)
        return alert, True, None


def _rpc(pin, schema, alert, **extra):
    request = {k:pin[k] for k in ("service", "plugin_id", "plugin_version", "binding")}
    request.update(schema=schema, alert=alert, sent_ns=monotonic_ns(), **extra)
    # Same Agent transport and bounded workers as verification. No tool or model route.
    reply = runtime_plugins._post(pin["endpoint"], request)
    now = monotonic_ns()
    _check(0 <= now-request["sent_ns"] <= _NS and set(reply) == {"request_sha256", "facts"}
           and reply["request_sha256"] == canonical_digest(request))
    facts = reply["facts"]
    _check(facts["operation_id"] == alert["operation_id"] and _EVENT.fullmatch(facts["event_id"])
           and _EVENT.fullmatch(facts["motion_operation_id"]))
    return facts, request["sent_ns"], now


def _record(journal, req, state, operation, nav, pins, alert, facts=None):
    _check(_pins(nav) == pins)
    with journal.lock:
        task = journal.get(req["id"])
        _check(_step(task, req) == (operation, nav))
        event = dict(request_id=req["request_id"], origin=alert["parent_event_id"], grant=alert["grant"])
        if facts:
            event.update(receipt_sha256=canonical_digest(facts), event=facts["event_id"],
                         observed_ns=facts.get("observed_ns", facts.get("accepted_ns")))
        journal.exchange_event(task, "stop."+state, {"handover": event}, operation)


def _handover(journal, request, result, fresh):
    state = "unavailable"
    operation = None
    try:
        operation, nav = _step(journal.get(request["id"]), request)
        pins = _pins(nav)
        control, witness, grant = pins
        alert, notify, accepted = _reserve(journal, request, fresh, operation, nav, grant)
        state = "unknown"
        _check(_pins(nav) == pins and _step(journal.get(request["id"]), request) == (operation, nav))
        schema = "edge.stop.alert.v1" if notify else "edge.stop.lookup.v1"
        ack, _, received = _rpc(control, schema, alert)
        _check(set(ack) == {"operation_id", "motion_operation_id", "accepted", "accepted_ns", "event_id"}
               and accepted in (None, canonical_digest(ack))
               and ack["accepted"] is True and type(ack["accepted_ns"]) is int
               and alert["issued_ns"] <= ack["accepted_ns"] <= received
               and ack["accepted_ns"] - alert["issued_ns"] <= _NS)
        _record(journal, request, "accepted", operation, nav, pins, alert, ack)
        state = "accepted"
        sample, sent, received = _rpc(witness, "edge.stop.witness.v1", alert, receipt=ack)
        _check(set(sample) == {"operation_id", "motion_operation_id", "observed_ns", "event_id",
                               "alert_event_id", "stopped"}
               and sample["motion_operation_id"] == ack["motion_operation_id"]
               and sample["alert_event_id"] == ack["event_id"] and sample["event_id"] != ack["event_id"]
               and sample["stopped"] is True and type(sample["observed_ns"]) is int
               and ack["accepted_ns"] < sample["observed_ns"] and sent <= sample["observed_ns"] <= received)
        _record(journal, request, "stopped", operation, nav, pins, alert, sample)
        state = "stopped"
    except (KeyError, IndexError, TypeError, ValueError, OSError, PluginUnavailable):
        if state in ("unknown", "accepted"):
            # A revoked pin or changed task must not acquire a new receipt.
            with journal.lock:
                task = journal.get(request["id"])
                if task and task["state"] in ("RUNNING", "WAITING") and task["cursor"] == request["active"]:
                    journal.exchange_event(task, "stop.unconfirmed", {
                        "handover": {"request_id": request["request_id"], "state": state}}, operation)
    return dict(result, handover=state, detail=_MESSAGE[state] +
                "对话未发制动指令，未改线。请联系原控制方核实，紧急情况请使用现场急停。")


def reply(journal, request, classify):
    # Only a first decision invokes classify. This is durable across restarts.
    fresh = False

    def decide(task):
        nonlocal fresh
        fresh = True
        return classify(task)

    result, _ = journal.dialogue(request, decide)
    public = {k: result[k] for k in ("id", "trace_id", "request_id", "decision", "detail", "code")}
    if result["code"] != "duplex.stop_requested" or not os.environ.get("EDGE_STOP_HANDOVER"):
        return public
    if not (journal.get(request["id"]).get("sequence") or {}).get("route_binding"):
        return public
    return _handover(journal, request, public, fresh)
