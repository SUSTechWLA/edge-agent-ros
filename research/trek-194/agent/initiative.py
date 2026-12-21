"""SDD-187. Trusted, per-Agent assembly. No dependency on a station implementation."""

import os
import re
from contextlib import contextmanager
from copy import deepcopy
from threading import RLock
from uuid import uuid4

from edge_contracts import initiative as contract
from edge_contracts import mission_constraints
from edge_contracts.descriptor import binding
from edge_contracts.errors import Refused
from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest

from .kernel import read_authority
from .kernel.authorization import require_effect_allowed, step_timed_out


class Admission:
    def __init__(self, journal, services, catalog, provider, task_id, order_sha256, *, adaptive=False):
        self.approval = (task_id, order_sha256)
        self.adaptive = adaptive
        self.journal, self.services, self.catalog = journal, services, catalog
        self.provider = provider
        self.lock = RLock()
        self.open = True
        self.tickets = {}
        self.calls = {}

    def pin(self):
        cap = self.provider.manifest
        actual = self.catalog().get(cap["id"])
        require(
            actual
            and binding(actual) == binding(cap)
            and actual.get("outcomes") == contract.OUTCOMES
            and actual.get("accepts_trace") is True
            and not actual.get("draining")
            and actual.get("status") not in ("draining", "offline", "unavailable"),
            "tool_unavailable",
        )
        required = self.services.requirements(cap, self.services.load_policy())
        require(required == [contract.VERIFY], "verification_policy")
        pin = self.services.snapshot().pin(contract.VERIFY)
        peer = self.provider.peer
        require(
            pin["endpoint"] == peer["endpoint"]
            and pin["plugin_id"] == peer["id"]
            and pin["plugin_version"] == peer["version"],
            "witness_replaced",
        )
        return pin

    def constrained_args(self, entry):
        """Reconstruct the only acceptable proposal from the unchanged order."""
        cap = self.provider.manifest
        text = entry["text"]
        goals = mission_constraints.goals(text, self.provider.catalog)
        require(
            self.adaptive and self.provider.adaptive is True and goals
            and cap.get("parameters") == contract.PARAMETERS
            and cap["version"] == contract.VERSION and cap["effect"] == "idempotent"
            and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/initiative", cap["endpoint"])
            and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/verify", entry["pin"]["endpoint"]),
            "unsupported_constraints",
        )
        catalog = self.provider.catalog
        contract.validate(goals, catalog)
        if goals[0].startswith("inspect:") and "supply" not in goals:
            require(catalog.get("inspection") == mission_constraints.DOORWAY, "doorway_not_supported")
        return contract.arguments(
            text, goals, catalog, entry["task_id"], entry["trace_id"], binding(cap), adaptive=True
        )

    def pending(self, task, cap, text, step):
        entry = self.tickets.get(task["id"])
        if not entry:
            return False
        try:
            require(
                task["text"] == text == entry["text"] and task["trace_id"] == entry["trace_id"]
                and task["steps"] == [step] and step == entry["pending"]
                and binding(cap) == step["binding"]
                and self.valid(entry, None, pending=True)
                and entry["pin"] == self.pin(),
                "stale_constrained_order",
            )
        except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
            raise Refused("原委托限制、站点或核验绑定已变更，禁止新派发。") from exc
        # Only an independently reconstructed constraint can qualify for a narrow exception.
        return "constraints" in entry

    def plan(self, text, caps, trace):
        try:
            cap = self.provider.manifest
            require(
                self.open and trace and cap["id"] in caps and binding(caps[cap["id"]]) == binding(cap),
                "station_not_admitted",
            )
            task, event_trace = (trace.context[k] for k in ("task_id", "trace_id"))
            require((task, digest(text)) == self.approval, "unapproved_order")
            constrained = False
            try:
                require_effect_allowed(cap, text)
            except Refused as exc:
                if (not self.adaptive or getattr(exc, "code", None) not in (
                        "planner.query_read_only", "planner.conditional_motion")
                        or not mission_constraints.accepts(text)):
                    raise
                constrained = True
            pin = self.pin()
            entry = dict(text=text, task_id=task, trace_id=event_trace, pin=pin)
            if constrained:
                entry["constraints"] = self.constrained_args(entry)
            require(
                self.valid(entry, None) and not self.journal.get(task)["llm_calls"],
                "prior_request_needs_review",
            )
            with self.lock:
                require(task not in self.tickets, "reconcile_proposal")
                self.tickets[task] = entry
            args = self.provider.propose(
                text, task, event_trace, lambda role, facts, rev: self.ask(entry, role, facts, rev, None)
            )
            require(self.open and pin == self.pin(), "stale_binding")
            if constrained:
                require(args == entry["constraints"] == self.constrained_args(entry), "changed_obligations")
            entry["args"] = deepcopy(args)
            check = dict(
                required=[contract.VERIFY], pins=[pin], decisions=[], outcomes=dict(contract.OUTCOMES)
            )
            step = dict(
                tool=cap["id"],
                version=cap["version"],
                binding=binding(cap),
                args=args,
                verification=check,
                status="PENDING",
            )
            entry["pending"] = deepcopy(step)
            return "local/initiative@" + contract.VERSION, [step]
        except Refused:
            raise
        except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
            raise Refused("自主委托未派发，需补充目标或核对站点与模型授权。") from exc

    def valid(self, entry, op, review=None, *, pending=False):
        if (
            not self.open
            or self.provider.draining
            or read_authority.load() is not None
            or any(
                k in os.environ for k in ("EDGE_FIXED_REQUEST", "EDGE_FEEDBACK_POLICY", "EDGE_WORLD_POLICY")
            )
            or (entry["task_id"], digest(entry["text"])) != self.approval
        ):
            return False
        if "constraints" in entry and self.constrained_args(entry) != entry["constraints"]:
            return False
        if "args" in entry and not self.provider.validate_assignment(entry["args"]):
            return False
        item = self.journal.get(entry["task_id"])
        if (
            not item
            or item["id"] != entry["task_id"]
            or item["cursor"] != 0
            or item["text"] != entry["text"]
            or item["trace_id"] != entry["trace_id"]
            or item.get("trigger") != dict(kind="user", source="user", id=entry["task_id"])
            or any(item.get(k) for k in ("program", "skill", "sequence", "entity_binding"))
        ):
            return False
        if pending:
            return item["state"] == "RUNNING" and item["steps"] == [entry["pending"]]
        if not op:
            return item["state"] == "PLANNING" and not item["steps"]
        if item["state"] not in ("RUNNING", "WAITING") or len(item["steps"]) != 1:
            return False
        step = item["steps"][0]
        grant = step.get("verification") or {}
        return (
            step.get("operation_id") == op
            and step["args"] == entry.get("args")
            and step["tool"] == self.provider.manifest["id"]
            and step["version"] == contract.VERSION
            and "started_at" in step
            and not step_timed_out(step)
            and step["binding"] == binding(self.provider.manifest)
            and grant.get("required") == [contract.VERIFY]
            and grant.get("pins") == [entry["pin"]]
            and grant.get("decisions") == []
            and grant.get("outcomes") == contract.OUTCOMES
            and (
                (step["status"] == "RUNNING" and "candidate" not in grant)
                if review is None
                else (
                    step["status"] == "VERIFYING"
                    and review["started_at"] == step["started_at"]
                    and digest(grant.get("candidate")) == digest(review["evidence"])
                )
            )
        )

    def reviewing(self, request):
        entry = self.tickets.get(request["task_id"])
        return bool(
            entry and self.valid(entry, request["operation_id"], request) and self.pin() == entry["pin"]
        )

    def active(self, request):
        op, context = request["operation_id"], request["trace"]
        entry = self.tickets.get(context["task_id"])
        if not entry or entry.get("args") != request["arguments"] or not self.valid(entry, op):
            return False
        actual = self.journal.provider_context(self.journal.get(entry["task_id"]), op)
        return bool(actual.get("parent_event_id")) and actual == context and self.pin() == entry["pin"]

    def authorize(self, request):
        with self.lock:
            key = request["context"]["call_id"]
            registered = self.calls.get(key)
            if not registered:
                return False
            entry, op, expected = registered
            return (
                expected == digest([request[k] for k in ("role", "context", "facts", "revision")])
                and self.valid(entry, op)
                and self.pin() == entry["pin"]
            )

    def ask(self, entry, role, facts, revision, op):
        require(self.valid(entry, op) and self.pin() == entry["pin"], "stale_model_request")
        require(
            (role == contract.PLAN and revision == 0 and op is None)
            or (role == contract.REVIEW and revision == 1 and op is None)
            or (role == contract.RESOLVE and op)
            or (role == contract.RECHECK and op and getattr(self.provider, "adaptive", False)),
            "invalid_role",
        )
        # One use per role. A correction must follow an accepted proposal on the same operation.
        with self.lock:
            used = entry.setdefault("consulted", {})
            require(role not in used, "duplicate_role")
            if role == contract.REVIEW:
                require(used.get(contract.PLAN) == (None, 0), "review_without_plan")
            if role == contract.RECHECK:
                require(used.get(contract.RESOLVE) == (op, revision), "recheck_without_selection")
            used[role] = None
        call = uuid4().hex
        task = self.journal.get(entry["task_id"])
        meta = dict(
            module="station",
            layer="model",
            call_id=call,
            request_id=call,
            input_sha256=digest(facts),
            role=role,
            revision=revision,
        )
        parent = self.journal.exchange_event(task, "model.request", meta, op)
        ctx = dict(
            task_id=entry["task_id"],
            trace_id=entry["trace_id"],
            parent_event_id=parent,
            request_id=call,
            call_id=call,
        )
        if op:
            ctx["operation_id"] = op
        with self.lock:
            self.calls[call] = entry, op, digest([role, ctx, facts, revision])
        try:
            result = self.advisor.ask(role, ctx, facts, revision)
            require(self.valid(entry, op) and self.pin() == entry["pin"], "withdrawn")
        except Exception:
            self.journal.exchange_event(task, "model.error", dict(meta, code="advice.rejected"), op)
            raise
        finally:
            with self.lock:
                self.calls.pop(call, None)
        self.journal.exchange_event(task, "model.response", dict(meta, output_sha256=digest(result)), op)
        with self.lock:
            used[role] = (op, revision)
        return result

    def resolve(self, request, role, facts, revision):
        require(self.active(request), "withdrawn")
        return self.ask(
            self.tickets[request["trace"]["task_id"]], role, facts, revision, request["operation_id"]
        )


@contextmanager
def attached(journal, services, catalog, provider, advisor_factory, *, task_id, order_sha256, adaptive=False):
    """Explicit assembly in a private Agent. Disarm and drain before withdrawing."""
    require(not getattr(journal, "station_planner", None), "planner_already_installed")
    require(type(adaptive) is bool and getattr(provider, "adaptive", False) is adaptive, "mode_mismatch")
    require(not getattr(journal, "station_intent", None), "intent_already_installed")
    gate = Admission(journal, services, catalog, provider, task_id, order_sha256, adaptive=adaptive)
    with advisor_factory(gate.authorize) as advisor:
        gate.advisor = advisor
        provider.attach(gate.active, gate.resolve, gate.reviewing)
        callback = gate.plan
        check = gate.pending
        journal.station_intent = check
        journal.station_planner = callback
        try:
            yield advisor
        finally:
            gate.open = False
            if journal.station_planner is callback:
                del journal.station_planner
            if getattr(journal, "station_intent", None) is check:
                del journal.station_intent
            provider.stop()
