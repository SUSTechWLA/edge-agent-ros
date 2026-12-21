"""SDD-194. Station-owned, per-role routing for the existing read-only model.consult client."""
from contextlib import ExitStack
from copy import deepcopy
from inspect import iscoroutinefunction
from threading import RLock

from agent.mission_advice import Advice
from edge_contracts import initiative
from edge_contracts.frontier_brain import LOCAL_PROVIDERS

# Local proposals first. Only a *new* conflict review may escalate. No retries here.
CORRECTIONS = frozenset((initiative.REVIEW, initiative.RECHECK))


class MissionRouting:
    """One deployment-selected policy per job. No credential or endpoint in user text."""

    def __init__(self, roles, authorize, *, mode, routes, local=None, cloud=None,
                 authorize_egress=None, connected=None):
        if mode not in ("local", "cloud", "hybrid"):
            raise ValueError("model.routing_mode")
        if not set(roles) <= {initiative.PLAN, initiative.RESOLVE, *CORRECTIONS}:
            raise ValueError("model.role_denied")
        self.mode = mode
        self._roles = frozenset(roles)
        self._connected = connected
        self._clients = {}
        self._used = set()
        self._active = False
        self._lock = RLock()
        self._stack = None
        self.records = []
        for name, profile in (("local", local), ("cloud", cloud)):
            if name != mode and mode != "hybrid":
                continue
            target = routes.get("routes", {}).get((profile or {}).get("model"))
            if not isinstance(target, dict) or (target.get("provider") in LOCAL_PROVIDERS) != (name == "local"):
                raise ValueError("model.route_scope")
            subset = {k: v for k, v in roles.items()
                      if name == "local" or mode == "cloud" or k in CORRECTIONS}
            if name == "cloud" and any(not callable(f) or iscoroutinefunction(f)
                                       or iscoroutinefunction(f.__call__) for f in (connected, authorize_egress)):
                raise ValueError("model.egress_denied")
            self._clients[name] = Advice(
                profile, subset, authorize, routes=routes,
                authorize_egress=self._authorized(authorize_egress) if name == "cloud" else None)

    def _authorized(self, check):
        def authorized(grant):
            return (self._active and self._connected() is True
                    and (self.mode == "cloud" or grant["role"] in CORRECTIONS)
                    and check(grant) is True and self._connected() is True and self._active)
        return authorized

    def __enter__(self):
        if self._stack is not None:
            raise ValueError("model.closed")
        self._stack = ExitStack()
        try:
            for client in self._clients.values():
                self._stack.enter_context(client)
            self._active = True
            return self
        except BaseException:
            self._stack.close()
            raise

    def __exit__(self, *exc):
        self._active = False
        with self._lock:
            return self._stack.__exit__(*exc)

    def ask(self, role, context, facts, revision):
        with self._lock:
            if not self._active or role not in self._roles:
                raise ValueError("model.closed")
            key = context["call_id"]
            if key in self._used:
                raise ValueError("model.duplicate")
            self._used.add(key)
            route, decision = self.mode, "station_profile"
            if route == "hybrid":
                route, decision = "local", "local_first"
                if role in CORRECTIONS:
                    if self._connected() is True:
                        route, decision = "cloud", "review_conflict"
                    else:
                        decision = "offline_before_send"
            client = self._clients[route]
            start = len(client.records)
            try:
                answer = client.ask(role, context, facts, revision)
                if not self._active:
                    client.records[-1].update(status="rejected", error="model.withdrawn", proposal=None)
                    raise ValueError("model.withdrawn")
                return answer
            finally:
                self.records.extend(dict(deepcopy(row), route=route, decision=decision)
                                    for row in client.records[start:])
