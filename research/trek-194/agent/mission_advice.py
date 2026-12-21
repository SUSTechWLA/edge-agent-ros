"""SDD-189. Trusted synchronous assembly of the existing read-only model.consult service."""
import asyncio
from copy import deepcopy
import hashlib
import http.client
import inspect
import json
from pathlib import Path
import re
import sys
import threading
import time

from edge_contracts import model_advice as wire
from edge_contracts.descriptor import canonical, resolve_schema, validate_instance
from edge_contracts.events import identifier, scrub
from edge_contracts.frontier_brain import LOCAL_PROVIDERS, route_matches_provider
from edge_contracts.model_receipt import ollama_chat_content, validate_ollama_receipt
from edge_contracts.skill_catalog import distinct_object
from edge_contracts.trace_content import clean_text

from . import model_advice

# SoftRuntime still uses the legacy standalone plugin_descriptor import.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from .soft_runtime import SoftRuntime
finally:
    sys.path.pop(0)


PLUGIN = "edge.mission.advice"
VERSION = "1.1.1"
MAX_RESPONSE = 256 * 1024


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _safe(value):
    """Reject sensitive facts or proposals. Do not store thought/reasoning channels."""
    if scrub(value) != value:
        raise ValueError("model.sensitive_field")
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in ("thinking", "reasoning", "reasoning_content", "chain_of_thought"):
                raise ValueError("model.sensitive_field")
            _safe(child)
    elif isinstance(value, list):
        for child in value:
            _safe(child)
    elif isinstance(value, str) and (clean_text(value) != value or re.search(r"(?i)</?think(?:ing)?>", value)):
        raise ValueError("model.sensitive_field")


def _closed(schema):
    if schema["type"] == "object":
        if schema.get("additionalProperties") is not False:
            raise ValueError("model.open_schema")
        for child in schema.get("properties", {}).values():
            _closed(child)
    if schema["type"] == "array":
        if "items" not in schema:
            raise ValueError("model.open_schema")
        _closed(schema["items"])


def _profile_binding(profile, routes, authorize_egress):
    if type(profile) is not dict or set(profile) != {"url", "model", "options", "timeout_s", "think"}:
        raise ValueError("model.invalid_profile")
    model, seconds = profile["model"], profile["timeout_s"]
    endpoint = isinstance(profile["url"], str) and re.fullmatch(
        r"http://127\.0\.0\.1:([1-9]\d{0,4})", profile["url"], re.ASCII)
    if (not endpoint or int(endpoint[1]) > 65535 or type(model) is not str
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]{0,127}", model)
            or type(seconds) not in (int, float) or not 0.001 <= seconds <= 60
            or type(profile["think"]) is not bool or type(profile["options"]) is not dict
            or set(profile["options"]) - {"temperature", "num_ctx", "num_predict", "num_thread"}):
        raise ValueError("model.invalid_profile")
    # Only the station can supply a different Adapter snapshot. Never learn permissions from /health.
    if routes is None:
        routes = {"schema_version": 1, "routes": {model: {"provider": "ollama", "model": model}}}
    if (type(routes) is not dict or set(routes) != {"schema_version", "routes"}
            or type(routes["schema_version"]) is not int or routes["schema_version"] != 1
            or type(routes["routes"]) is not dict or model not in routes["routes"]):
        raise ValueError("model.invalid_routes")
    target = routes["routes"][model]
    if (type(target) is not dict or set(target) != {"provider", "model"}
            or not route_matches_provider(model, target["provider"]) or type(target["model"]) is not str
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]{0,127}", target["model"])):
        raise ValueError("model.invalid_routes")
    if target["provider"] not in LOCAL_PROVIDERS:
        if not callable(authorize_egress) or inspect.iscoroutinefunction(authorize_egress):
            raise ValueError("model.egress_denied")
        if set(profile["options"]) - {"temperature", "num_predict"} or profile["think"]:
            raise ValueError("model.invalid_profile")
    return int(endpoint[1]), wire.digest(routes), target["provider"], target["model"]


def _policy_source(callback):
    if callback is None:
        return b""
    policy = callback if inspect.isroutine(callback) else type(callback)
    try:
        path = inspect.getsourcefile(policy)
    except TypeError:
        path = None
    source = Path(path).read_bytes() if path and Path(path).is_file() else b""
    return _encode([policy.__module__, policy.__qualname__, hashlib.sha256(source).hexdigest()])


def _exchange(port, expires_ns, path, body=None, headers=None):
    seconds = (expires_ns - time.monotonic_ns()) / 1e9
    if seconds <= 0:
        raise TimeoutError()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=seconds)
    try:
        conn.request("POST" if body else "GET", path, body, headers=headers or {})
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("model.invalid_receipt")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=distinct_object)
        if type(data) is not dict:
            raise ValueError("model.invalid_receipt")
        return response.status, data
    finally:
        conn.close()


class Advice:
    """One mission per context. A call_id is consumed once, including failed submissions."""

    def __init__(self, profile, roles, authorize, *, routes=None, authorize_egress=None):
        self._profile, self._roles = deepcopy(profile), deepcopy(roles)
        self._port, self._route, self._provider, self._upstream = _profile_binding(
            self._profile, deepcopy(routes), authorize_egress)
        self._authorize = authorize
        self._egress = authorize_egress
        if not callable(authorize) or inspect.iscoroutinefunction(authorize) or not self._roles:
            raise ValueError("model.invalid_policy")
        for name, (prompt, schema) in self._roles.items():
            identifier(name, "role")
            if (not isinstance(prompt, str) or not prompt.strip()
                    or type(schema) is not dict or schema.get("type") != "object"):
                raise ValueError("model.invalid_role")
            _safe(prompt)
            _closed(resolve_schema(schema, None))
            _safe(schema)
        self.assembly_digest = "sha256:" + hashlib.sha256(
            Path(__file__).read_bytes() + Path(model_advice.__file__).read_bytes()
            + _policy_source(authorize) + _policy_source(authorize_egress)
            + _encode([self._profile, self._roles, self._route])).hexdigest()
        self.records, self.events = [], []
        self._seen = set()
        self._lock = threading.Lock()
        self._active = False
        self._loop = None

    async def _install(self):
        self._host = SoftRuntime(on_event=self.events.append)
        await model_advice.install(self._host, dict.fromkeys(self._roles, self._consult),
                                   self._authorize, assembly_digest=self.assembly_digest)
        descriptor = {
            "id": PLUGIN, "version": VERSION, "kind": "tool", "class": "soft", "runtime": "inproc",
            "effects": "read", "hot_reload": True, "content_digest": self.assembly_digest,
            "provides": [{"type": "tool", "name": "ask", "schema_ref": "contract/ask@1"}],
            "requires": [dict(wire.REFERENCE)], "config_schema": {"type": "object"},
            "resources": {"shutdown_ms": 4000, "max_inflight": 1},
        }
        await self._host.install(descriptor, lambda ctx: ctx.tools.register("ask", ctx.require(wire.SERVICE)))

    def __enter__(self):
        if self._loop is not None:
            raise ValueError("model.closed")
        self._loop = asyncio.new_event_loop()
        try:
            self._loop.run_until_complete(self._install())
        except BaseException:
            self._loop.close()
            raise
        self._active = True
        return self

    def __exit__(self, *exc):
        self._active = False
        with self._lock:
            try:
                for plugin in (PLUGIN, model_advice.PLUGIN):
                    self._loop.run_until_complete(self._host.drain(plugin))
                    self._loop.run_until_complete(self._host.remove(plugin))
            finally:
                self._loop.close()

    async def _consult(self, request):
        context = request["context"]
        prompt, schema = self._roles[request["role"]]
        model = self._profile["model"]
        headers = {"Content-Type": "application/json", **wire.correlation_headers(context)}
        payload = dict(model=model, stream=False, options=self._profile["options"],
                       expected_route_sha256=self._route, think=self._profile["think"], format=schema,
                       messages=[dict(role="system", content=prompt),
                                 dict(role="user", content=_encode(request["facts"]).decode())])
        body = _encode(payload)
        row = self.records[-1]
        row["input_sha256"] = hashlib.sha256(body).hexdigest()
        expiry = request["expires_ns"]
        status, health = await asyncio.to_thread(_exchange, self._port, expiry, "/health")
        if status != 200 or health != {"status": "ready", "route_sha256": self._route}:
            raise ValueError("model.route_changed")
        if not self._active or self._authorize(deepcopy(request)) is not True:
            raise ValueError("model.withdrawn")
        grant = dict(role=request["role"], context=context, revision=request["revision"],
                     provider=self._provider, upstream_model=self._upstream,
                     profile_sha256=wire.digest(self._profile), input_sha256=row["input_sha256"], payload=payload)
        if self._provider not in LOCAL_PROVIDERS:
            if self._egress(deepcopy(grant)) is not True:
                raise ValueError("model.egress_denied")
            # The station can withdraw a request while policy checks are in progress.
            if not self._active or self._authorize(deepcopy(request)) is not True:
                raise ValueError("model.withdrawn")
        status, reply = await asyncio.to_thread(_exchange, self._port, expiry, "/api/chat", body, headers)
        if status != 200:
            if reply.get("call_id") == context["call_id"] and re.fullmatch("[a-f0-9]{32}", reply.get("event_id", "")):
                row["adapter"] = dict(call_id=reply["call_id"], event_id=reply["event_id"])
            if status == 409 and reply.get("error") in ("model.route_changed", "model.duplicate_call"):
                raise ValueError(reply["error"])
            raise ValueError("model.adapter_failure")
        adapter = reply["adapter"]
        if (any(adapter.get(k) != context[k] for k in ("task_id", "request_id", "call_id"))
                or adapter.get("route_sha256") != self._route or adapter.get("upstream_model") != self._upstream
                or not re.fullmatch("[a-f0-9]{32}", adapter.get("event_id", ""))
                or not re.fullmatch(r"\d+\.\d+\.\d+", adapter.get("adapter_version", ""))):
            raise ValueError("model.invalid_receipt")
        # Only pre-1.3 adapters may omit provider. A direct route always requires its identity.
        if ("provider" in adapter or self._provider == "llamacpp"
                or tuple(map(int, adapter["adapter_version"].split("."))) >= (1, 3, 0)):
            if adapter.get("provider") != self._provider:
                raise ValueError("model.invalid_receipt")
        row["adapter"] = {key: adapter[key] for key in ("adapter_version", "route_sha256", "upstream_model",
                          "event_id", "call_id", "task_id", "request_id")}
        row["adapter"].update(provider=self._provider, alias=model)
        if self._provider in LOCAL_PROVIDERS:
            validate_ollama_receipt({"model": adapter.get("reported_model")}, self._upstream, require_model=True)
            row["adapter"]["reported_model"] = adapter["reported_model"]
        row["usage"] = {k: reply[k] for k in ("prompt_eval_count", "eval_count")
                        if type(reply.get(k)) is int and reply[k] >= 0}
        if self._provider not in LOCAL_PROVIDERS and self._egress(deepcopy(grant)) is not True:
            raise ValueError("model.withdrawn")
        text = ollama_chat_content(reply, model, require_done=True, require_model=True, require_stop=True)
        if reply["message"].get("role") != "assistant":
            raise ValueError("model.invalid_receipt")
        value = json.loads(text, object_pairs_hook=distinct_object)
        validate_instance(schema, value)
        _safe(value)
        row["output_sha256"] = wire.digest(value)
        return value

    async def _invoke(self, request):
        call = request["context"]["call_id"]
        pin = await self._host.freeze(PLUGIN, "ask", call)
        try:
            reply = await self._host.call(pin, request)
            return wire.accept(request, reply, revision=request["revision"],
                               active=self._active and self._authorize(deepcopy(request)) is True)
        finally:
            await self._host.release(call)

    def ask(self, role, context, facts, revision):
        with self._lock:
            started = time.monotonic_ns()
            row = dict(role=None, context={}, revision=None, status="rejected", error=None,
                       input_sha256=None, output_sha256=None, proposal=None, adapter={}, usage={})
            self.records.append(row)
            try:
                request = wire.request(role, context, deepcopy(facts), revision=revision,
                                       timeout_ms=int(1000 * self._profile["timeout_s"]))
                row.update(role=role, context=dict(request["context"]), revision=revision)
                if not self._active:
                    raise ValueError("model.closed")
                call = request["context"]["call_id"]
                if call in self._seen:
                    raise ValueError("model.duplicate")
                self._seen.add(call)
                canonical(request["facts"])
                _safe(request["facts"])
                proposal = self._loop.run_until_complete(self._invoke(request))
                row.update(status="accepted", proposal=deepcopy(proposal))
                return proposal
            except Exception as exc:
                # Neither errors from policy code nor raw model output belong in a trace.
                known = {"model.invalid_request", "model.invalid_context", "model.advice_too_large",
                         "model.closed", "model.expired", "model.duplicate", "model.role_denied",
                         "model.withdrawn", "model.stale_or_unbound", "model.sensitive_field",
                         "model.route_changed", "model.adapter_failure", "model.invalid_receipt",
                         "model.egress_denied", "model.duplicate_call"}
                reason = "model.expired" if isinstance(exc, TimeoutError) else str(exc)
                row["error"] = reason if reason in known else "model.consult_failed"
                raise ValueError(row["error"]) from None
            finally:
                row["elapsed_ms"] = round((time.monotonic_ns() - started) / 1e6, 3)
