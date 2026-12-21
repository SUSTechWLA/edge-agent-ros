"""Ollama-compatible Model Adapter for Trek (local Ollama, llama.cpp and cloud providers)."""
import argparse
import hashlib
import ipaddress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))
from edge_contracts.events import IDENTIFIER
from edge_contracts.frontier_brain import LOCAL_PROVIDERS, route_matches_provider
from edge_contracts.model_receipt import CORRELATION_HEADERS, ModelReceiptError, validate_ollama_receipt
from module_journal import ModuleJournal
from author_tool import writer_lock
from structured import current_schema, matches
import indoor_vision

MODEL_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]{0,127}")
KEEP_ALIVE = re.compile(r"-1|0|[1-9][0-9]{0,3}[smh]")
ADAPTER_VERSION = "1.3.0"
CLOUD_PROVIDERS = ("deepseek", "anthropic", "openai", "gemini")
PROVIDERS = LOCAL_PROVIDERS + CLOUD_PROVIDERS
# Deployment policy, not a live measurement or a per-request server reconfiguration.
LLAMACPP_POLICY = {"num_ctx": 8192, "num_thread": 2, "think": False, "keep_alive": -1}
FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.S | re.I)
MAX_BODY = 131072
TIMEOUT = 75


def parse_correlation_headers(headers):
    if headers is None:
        return {}
    corr = {}
    for key, header_name in CORRELATION_HEADERS:
        raw_values = headers.get_all(header_name, []) if hasattr(headers, "get_all") else [headers.get(header_name)]
        if key == "request_id" and (len(raw_values) > 1 or any(
                v is not None and (not isinstance(v, str) or not v.strip() or not v.isascii()) for v in raw_values)):
            raise Fault("request_invalid")
        values = [v.strip() for v in raw_values if v is not None and str(v).strip() != ""]
        if not values:
            continue
        if len(values) != 1 or not IDENTIFIER.fullmatch(values[0]):
            raise Fault("request_invalid")
        corr[key] = values[0]
    return corr


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def unique(pairs):
    value = {}
    for k, v in pairs:
        if k in value:
            raise ValueError("duplicate")
        value[k] = v
    return value


def loads(raw):
    data = json.loads(raw, object_pairs_hook=unique)
    encoded(data)  # Reject infinite numbers and unpaired surrogates before external calls.
    return data


def _strip_json_fence(text):
    match = FENCE_RE.match(text)
    return match.group(1).strip() if match else text


class Fault(Exception):
    def __init__(self, reason, status=400, upstream_status=None):
        self.reason, self.status, self.upstream_status = reason, status, upstream_status
        self.receipt = {}


def read_routes(directory):
    try:
        with (Path(directory) / "routes.json").open("rb") as handle:
            raw = handle.read(16385)
        if len(raw) > 16384:
            raise ValueError("size")
        data = loads(raw)
        if not isinstance(data, dict) or set(data) != {"schema_version", "routes"} or type(data["schema_version"]) != int or data["schema_version"] != 1:
            raise ValueError("version")
        routes = data["routes"]
        if not isinstance(routes, dict) or len(routes) > 64:
            raise ValueError("routes")
        for name, spec in routes.items():
            if (not MODEL_NAME.fullmatch(name) or not isinstance(spec, dict) or set(spec) != {"provider", "model"}
                    or not isinstance(spec["model"], str) or not MODEL_NAME.fullmatch(spec["model"])
                    or spec["provider"] not in PROVIDERS
                    or not route_matches_provider(name, spec["provider"])
                    or (spec["provider"] == "llamacpp" and not route_matches_provider(spec["model"], "llamacpp"))):
                raise ValueError("route")
        return routes, digest(data)
    except (OSError, ValueError, TypeError, RecursionError) as ex:
        raise Fault("config_invalid", 503) from ex


def messages_for(path, body):
    if path == "/api/generate":
        if not isinstance(body.get("prompt"), str) or not isinstance(body.get("system", ""), str):
            raise Fault("prompt_invalid")
        system = [{"role": "system", "content": body["system"]}] if body.get("system") else []
        return system + [{"role": "user", "content": body["prompt"]}]
    messages = body.get("messages")
    if (not isinstance(messages, list) or not 1 <= len(messages) <= 64
            or any(not isinstance(m, dict) or set(m) != {"role", "content"}
                   or m["role"] not in ("system", "user", "assistant") or not isinstance(m["content"], str)
                   for m in messages)):
        raise Fault("messages_invalid")
    return messages


def validate(path, body):
    if path not in ("/api/chat", "/api/generate"):
        raise Fault("not_found", 404)
    if not isinstance(body, dict):
        raise Fault("request_invalid")
    allowed = {"messages"} if path == "/api/chat" else {"prompt", "system"}
    if set(body) - {"model", "stream", "format", "options", "think", "keep_alive"} - allowed or body.get("stream", False) is not False:
        raise Fault("request_unsupported")
    if not isinstance(body.get("model"), str) or not MODEL_NAME.fullmatch(body["model"]):
        raise Fault("model_invalid")
    if "think" in body and type(body["think"]) is not bool:
        raise Fault("options_invalid")
    if "keep_alive" in body:
        keep = body["keep_alive"]
        if not ((type(keep) is int and -1 <= keep <= 86400) or (isinstance(keep, str) and KEEP_ALIVE.fullmatch(keep))):
            raise Fault("options_invalid")
    fmt = body.get("format")
    if fmt is not None and fmt != "json" and not isinstance(fmt, dict):
        raise Fault("format_invalid")
    opts = body.get("options", {})
    if not isinstance(opts, dict) or set(opts) - {"temperature", "num_ctx", "num_predict", "num_thread"}:
        raise Fault("options_invalid")
    for name, low, high, types in (("temperature", 0, 2, (int, float)), ("num_ctx", 128, 65536, (int,)),
                                   ("num_predict", 1, 8192, (int,)), ("num_thread", 1, 64, (int,))):
        if name in opts and (type(opts[name]) not in types or not low <= opts[name] <= high):
            raise Fault("options_invalid")
    return messages_for(path, body)


def _schema_instruction(fmt):
    if isinstance(fmt, dict) and (fmt.get("type", "object") != "object" or not current_schema(fmt)):
        raise Fault("format_unsupported")
    instruction = "Return one JSON object only."
    if isinstance(fmt, dict):
        instruction += " Follow this JSON Schema exactly: " + encoded(fmt).decode()
    return instruction


def _chat_completions(model, messages, temperature, max_tokens):
    return {"model": model, "messages": messages, "stream": False,
            "temperature": temperature, "max_tokens": max_tokens}


def _llamacpp_payload(body, model, messages):
    """Translate both non-streaming Ollama endpoints to one local chat completion."""
    fmt, opts = body.get("format"), body.get("options", {})
    context = opts.get("num_ctx", LLAMACPP_POLICY["num_ctx"])
    limit = opts.get("num_predict", min(2048, context - 1))
    if (body.get("think") or body.get("keep_alive") in (0, "0")
            or context > LLAMACPP_POLICY["num_ctx"] or limit >= context
            or opts.get("num_thread", LLAMACPP_POLICY["num_thread"]) != LLAMACPP_POLICY["num_thread"]):
        raise Fault("options_unsupported")
    if model == "qwen3:1.7b":
        # Match the tested Ollama template without changing caller data or the request digest.
        messages = [dict(item) for item in messages]
        if messages[0]["role"] == "system":
            messages[0]["content"] = "\n" + messages[0]["content"]
        for item in reversed(messages):
            if item["role"] == "user":
                item["content"] += " /no_think"
                break
    payload = _chat_completions(model, messages, opts.get("temperature", 0), limit)
    payload["chat_template_kwargs"] = {"enable_thinking": False}
    if isinstance(fmt, dict):
        if fmt.get("type", "object") != "object" or not current_schema(fmt):
            raise Fault("format_unsupported")
        payload["response_format"] = {
            "type": "json_schema", "json_schema": {"name": "trek", "strict": True, "schema": fmt}}
    elif fmt == "json":
        payload["response_format"] = {"type": "json_object"}
    return payload


def cloud_payload(provider, body, model, messages):
    fmt, opts = body.get("format"), body.get("options", {})
    max_tokens = opts.get("num_predict", 2048)
    temperature = opts.get("temperature", 0)

    if provider == "anthropic":
        sys_parts = [m["content"] for m in messages if m["role"] == "system" and m["content"]]
        convo = [m for m in messages if m["role"] != "system"]
        if not convo:
            convo = [{"role": "user", "content": "Proceed."}]
        if fmt is not None:
            sys_parts.append(_schema_instruction(fmt))
        payload = {
            "model": model,
            "messages": convo,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if sys_parts:
            payload["system"] = "\n".join(sys_parts)
        if body.get("think") is True:
            budget = max(1024, min(4096, max_tokens))
            payload["max_tokens"] = max(max_tokens, budget + 512)
            payload["temperature"] = 1
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
        return payload

    # OpenAI-compatible chat completions (DeepSeek, OpenAI GPT/Astra, Google Gemini)
    payload = _chat_completions(model, messages, temperature, max_tokens)
    if provider == "deepseek":
        thinking = "enabled" if body.get("think") is True else "disabled"
        payload["thinking"] = {"type": thinking}
    if fmt is not None:
        instruction = _schema_instruction(fmt)
        # Keep the caller's system message first and preserve the role order.
        if messages[0]["role"] == "system":
            payload["messages"] = [{**messages[0], "content": messages[0]["content"] + "\n" + instruction}, *messages[1:]]
        else:
            payload["messages"] = [{"role": "system", "content": instruction}, *messages]
        payload["response_format"] = {"type": "json_object"}
    return payload


def contact(provider, path, body):
    # A hard wall deadline also covers DNS and drip-fed replies on Windows and Linux.
    # The helper's argv, stdout failures and stderr carry no request or credentials.
    try:
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("upstream.py"))],
                                input=encoded({"provider": provider, "path": path, "body": body}),
                                capture_output=True, timeout=TIMEOUT, check=True)
        exchange = loads(result.stdout)
    except subprocess.TimeoutExpired as ex:
        raise Fault("timeout", 504) from ex
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as ex:
        raise Fault("transport_failed", 502) from ex
    if "error" in exchange:
        reason = exchange["error"]
        status = {"rate_limit": 429, "timeout": 504, "key_unavailable": 503, "local_url_invalid": 503}.get(reason, 502)
        raise Fault(reason, status, exchange.get("upstream_status"))
    return exchange["reply"]


def normalized_reply(provider, path, body, reply, *, upstream_model):
    try:
        if provider == "anthropic":
            stop_reason = reply.get("stop_reason", "end_turn")
            reason = "length" if stop_reason == "max_tokens" else ("stop" if stop_reason in ("end_turn", "stop_sequence") else stop_reason)
            blocks = reply.get("content", [])
            if not isinstance(blocks, list):
                raise ValueError("blocks")
            text_parts = [b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
            content = "".join(text_parts) if text_parts else ("" if reason == "length" else None)
            usage = reply.get("usage", {})
            metrics = {"prompt_eval_count": usage.get("input_tokens"), "eval_count": usage.get("output_tokens")}
        elif provider in CLOUD_PROVIDERS or provider == "llamacpp":
            if provider == "llamacpp":
                if reply.get("model") != upstream_model:
                    raise Fault("llamacpp_model_mismatch", 502)
                if ("error" in reply or not isinstance(reply.get("choices"), list)
                        or len(reply["choices"]) != 1):
                    raise Fault("reply_invalid", 502)
                choice = reply["choices"][0]
                opts = body.get("options", {})
                context = opts.get("num_ctx", LLAMACPP_POLICY["num_ctx"])
                limit = opts.get("num_predict", min(2048, context - 1))
                usage = reply.get("usage", {})
                prompt, generated = usage.get("prompt_tokens"), usage.get("completion_tokens")
                if (choice.get("finish_reason") != "stop" or reply.get("truncated") or choice.get("truncated")
                        or type(prompt) is not int or type(generated) is not int or prompt <= 0
                        or not 0 < generated <= limit or prompt + generated > context
                        or usage.get("total_tokens", prompt + generated) != prompt + generated):
                    raise Fault("llamacpp_incomplete", 502)
                message = choice["message"]
                if (message.get("role") != "assistant" or any(message.get(k) for k in
                        ("tool_calls", "function_call", "reasoning", "reasoning_content", "thinking", "refusal"))
                        or re.search(r"</?think(?:ing)?>", message["content"], re.I)):
                    raise Fault("reply_invalid", 502)
            first = reply["choices"][0]
            raw_finish = first["finish_reason"]
            reason = "stop" if raw_finish == "stop" else ("length" if raw_finish == "length" else raw_finish)
            content = first["message"]["content"]
            usage = reply.get("usage", {})
            metrics = {"prompt_eval_count": usage.get("prompt_tokens"), "eval_count": usage.get("completion_tokens")}
        else:
            # Validate the frozen route target before substituting the caller's alias.
            validate_ollama_receipt(reply, upstream_model, require_done=True)
            reason = reply.get("done_reason", "stop")
            content = reply["message"]["content"] if path == "/api/chat" else reply["response"]
            metrics = {k: reply.get(k) for k in ("prompt_eval_count", "eval_count")}
        if reason not in ("length", "stop") or not isinstance(content, str):
            raise ValueError("finish")
        if reason == "length":
            # Old clients may parse content without inspecting done_reason.
            content = ""
        elif not content.strip():
            raise Fault("empty_reply", 502)
        elif body.get("format") is not None:
            cleaned = _strip_json_fence(content) if provider in CLOUD_PROVIDERS else content
            value = loads(cleaned)
            if provider in CLOUD_PROVIDERS or provider == "llamacpp":
                if not isinstance(value, dict):
                    raise ValueError("object")
                if isinstance(body["format"], dict) and not matches(value, body["format"], [65536]):
                    raise Fault("schema_mismatch", 502)
            content = cleaned
        output = {"model": body["model"], "done": True, "done_reason": reason,
                  **{k: v for k, v in metrics.items() if type(v) is int and v >= 0}}
        if path == "/api/chat":
            output["message"] = {"role": "assistant", "content": content}
        else:
            output["response"] = content
        return output
    except ModelReceiptError as ex:
        raise Fault(ex.code.removeprefix("planner."), 502) from ex
    except (KeyError, IndexError, ValueError, TypeError, AttributeError, RecursionError) as ex:
        raise Fault("reply_invalid", 502) from ex


class Adapter:
    def __init__(self, routes, journal):
        self.routes, self.journal = routes, journal
        self.lock = threading.Lock()
        with journal.db:
            journal.db.execute("CREATE TABLE IF NOT EXISTS model_provider_pending("
                               "call_id TEXT PRIMARY KEY, parent TEXT NOT NULL, meta TEXT NOT NULL)")
        for call, parent, meta in journal.db.execute("SELECT call_id,parent,meta FROM model_provider_pending").fetchall():
            saved = loads(meta)
            saved_corr = saved.get("correlation") if isinstance(saved.get("correlation"), dict) else None
            self.emit(call, "failed", {**saved, "reason": "outcome_unknown"}, parent, correlation=saved_corr)

    def _allocate_call_id(self, requested_call_id):
        if isinstance(requested_call_id, str) and IDENTIFIER.fullmatch(requested_call_id):
            with self.lock:
                in_pending = self.journal.db.execute(
                    "SELECT 1 FROM model_provider_pending WHERE call_id=? LIMIT 1",
                    (requested_call_id,),
                ).fetchone()
                in_events = self.journal.db.execute(
                    "SELECT 1 FROM module_bus_events WHERE json_extract(event, '$.call_id')=? LIMIT 1",
                    (requested_call_id,),
                ).fetchone()
                if not in_pending and not in_events:
                    return requested_call_id
        return uuid.uuid4().hex

    def emit(self, call, stage, data, parent=None, correlation=None):
        corr = correlation if isinstance(correlation, dict) else (
            data.get("correlation") if isinstance(data.get("correlation"), dict) else {}
        )
        task_id = corr.get("task_id") if isinstance(corr.get("task_id"), str) else None
        operation_id = corr.get("operation_id") if task_id and isinstance(corr.get("operation_id"), str) else None
        trace_id = (corr.get("trace_id") or task_id) if task_id else call
        effective_parent = parent if parent is not None else (
            corr.get("parent_event_id") if isinstance(corr.get("parent_event_id"), str) else None
        )
        with self.lock, self.journal.db:
            # Opt-in pinned requests cannot be reissued under an automatically
            # generated ID. Check inside the admission lock for concurrent arrivals.
            if stage == "requested" and "expected_route_sha256" in data:
                if call != data["caller_call_id"] or self.journal.db.execute(
                        "SELECT 1 FROM module_bus_events WHERE json_extract(event, '$.call_id')=? LIMIT 1",
                        (call,)).fetchone():
                    raise Fault("duplicate_call", 409)
            envelope = {
                "module": "model.provider",
                "kind": "model.provider." + stage,
                "code": "model." + data.get("reason", stage),
                "trace_id": trace_id,
                "call_id": call,
                "task_id": task_id,
                "operation_id": operation_id,
                "parent_event_id": effective_parent,
                "level": "warn" if stage == "failed" else "info",
                "data": data,
            }
            if "request_id" in corr:
                envelope["request_id"] = corr["request_id"]
            event_id = self.journal.emit(envelope)
            if stage == "requested":
                self.journal.db.execute("INSERT INTO model_provider_pending VALUES(?,?,?)",
                                        (call, event_id, encoded(data).decode()))
            elif parent:
                self.journal.db.execute("DELETE FROM model_provider_pending WHERE call_id=?", (call,))
            return event_id

    def invoke(self, path, body, transport=contact, correlation=None):
        corr = dict(correlation) if isinstance(correlation, dict) else {}
        call = self._allocate_call_id(corr.get("call_id"))
        parent = None
        meta = {"request_sha256": digest(body), "protocol": path.removeprefix("/api/"),
                "adapter_version": ADAPTER_VERSION}
        if corr:
            meta["correlation"] = {k: corr[k] for k, _ in CORRELATION_HEADERS if k in corr}
            for key in ("attempt_id", "request_id"):
                if key in corr:
                    meta[key] = corr[key]
            if "call_id" in corr:
                meta["caller_call_id"] = corr["call_id"]
        started = time.monotonic()
        try:
            if path == indoor_vision.PATH:
                try:
                    request_body, messages = indoor_vision.request(body)
                except ValueError as error:
                    raise Fault("vision_request_invalid" if str(error) != "vision_role_disabled" else str(error)) from error
                meta.update(capture_sha256=body["capture_sha256"], image_sha256=body["image_sha256"],
                            role_version="1.0.0",source_sha256=indoor_vision.SOURCE_SHA256)
            else:
                request_body = body
                if isinstance(body, dict) and "expected_route_sha256" in body:
                    request_body = dict(body)
                    expected = request_body.pop("expected_route_sha256")
                    if (not isinstance(expected, str) or not re.fullmatch("[a-f0-9]{64}", expected)
                            or not isinstance(corr.get("call_id"), str) or not IDENTIFIER.fullmatch(corr["call_id"])):
                        raise Fault("request_invalid")
                    meta["expected_route_sha256"] = expected
                messages = validate(path, request_body)
            routes, version = read_routes(self.routes)
            if meta.get("expected_route_sha256", version) != version:
                meta["route_sha256"] = version
                raise Fault("route_changed", 409)
            alias = request_body["model"]
            if alias not in routes:
                raise Fault("route_missing", 404)
            provider, model = routes[alias]["provider"], routes[alias]["model"]
            if path == indoor_vision.PATH and (provider, model) != ("deepseek", indoor_vision.MODEL):
                raise Fault("vision_route_invalid", 503)
            meta.update(route_sha256=version, alias=alias, provider=provider, model=model)
            if provider == "llamacpp":
                payload = _llamacpp_payload(request_body, model, messages)
                meta["server_policy"] = dict(LLAMACPP_POLICY)
            elif provider in CLOUD_PROVIDERS:
                payload = cloud_payload(provider, request_body, model, messages)
            else:
                payload = {**request_body, "model": model, "stream": False}
            parent = self.emit(call, "requested", meta, correlation=corr)
            protocol = "/api/chat" if path == indoor_vision.PATH else path
            reply = transport(provider, protocol, payload)
            result = normalized_reply(provider, protocol, request_body, reply, upstream_model=model)
            if provider in LOCAL_PROVIDERS:
                meta["reported_model"] = reply.get("model")
            if path == indoor_vision.PATH:
                if result["done_reason"] != "stop":
                    raise Fault("vision_output_incomplete", 502)
                result["observation"] = loads(result.pop("message")["content"])
            completed = self.emit(call, "completed", {**meta, "done_reason": result["done_reason"],
                                                      "elapsed_ms": round((time.monotonic() - started) * 1000),
                                                      **{k: result[k] for k in ("eval_count", "prompt_eval_count") if k in result}}, parent, correlation=corr)
            result["adapter"] = {"call_id": call, "event_id": completed, "route_sha256": version,
                                 "upstream_model": model, "adapter_version": ADAPTER_VERSION, "provider": provider}
            if provider == "llamacpp":
                result["adapter"]["server_policy"] = dict(LLAMACPP_POLICY)
            if provider in LOCAL_PROVIDERS:
                result["adapter"]["reported_model"] = meta["reported_model"]
            for key in ("task_id", "request_id"):
                if key in corr:
                    result["adapter"][key] = corr[key]
            if path == indoor_vision.PATH:
                result["adapter"].update(role_version="1.0.0",source_sha256=indoor_vision.SOURCE_SHA256)
            return result
        except Fault as ex:
            if meta.get("provider") == "llamacpp" and ex.reason in {
                    "reply_invalid", "empty_reply", "reply_too_large", "schema_mismatch"}:
                ex.reason = "llamacpp_" + ex.reason
            if ex.reason == "duplicate_call":
                # Preserve the original request's event pair and pending state.
                call = uuid.uuid4().hex
            info = {**meta, "reason": ex.reason, "elapsed_ms": round((time.monotonic() - started) * 1000)}
            if ex.upstream_status is not None:
                info["upstream_status"] = ex.upstream_status
            failed = self.emit(call, "failed", info, parent, correlation=corr)
            ex.receipt = {"call_id": call, "event_id": failed}
            raise


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, value):
        wire = encoded(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)

    def do_GET(self):
        try:
            if self.path not in ("/health", "/api/tags"):
                raise Fault("not_found", 404)
            routes, version = read_routes(self.server.adapter.routes)
            result = ({"status": "ready", "route_sha256": version} if self.path == "/health"
                      else {"models": [{"name": name, "model": name} for name in sorted(routes)]})
        except Fault as ex:
            return self.reply(ex.status, {"error": "model." + ex.reason})
        self.reply(200, result)

    def do_POST(self):
        parsed = False
        try:
            if self.path not in ("/api/chat", "/api/generate", indoor_vision.PATH):
                raise Fault("not_found", 404)
            if self.path == indoor_vision.PATH and not ipaddress.ip_address(self.client_address[0]).is_loopback:
                raise Fault("vision_local_only", 403)
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None:
                raise Fault("request_invalid")
            size = int(lengths[0])
            limit = indoor_vision.MAX_JPEG * 4 // 3 + 1024 if self.path == indoor_vision.PATH else MAX_BODY
            if size > limit:
                raise Fault("request_too_large", 413)
            if size <= 0 or self.headers.get_content_type() != "application/json":
                raise Fault("request_invalid")
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise Fault("request_invalid")
            corr = parse_correlation_headers(self.headers)
            body = loads(raw)
            parsed = True
            result = self.server.adapter.invoke(self.path, body, correlation=corr)
        except (Fault, ValueError, TypeError, RecursionError, sqlite3.Error) as error:
            fault = error if isinstance(error, Fault) else Fault("request_invalid")
            if isinstance(error, sqlite3.Error):
                fault = Fault("journal_unavailable", 503)
            elif not parsed and self.path in ("/api/chat", "/api/generate"):
                try:
                    self.server.adapter.emit(uuid.uuid4().hex, "failed", {"reason": fault.reason})
                except (sqlite3.Error, OSError):
                    fault = Fault("journal_unavailable", 503)
            return self.reply(fault.status, {"error": "model." + fault.reason, **fault.receipt})
        self.reply(200, result)


class Server(ThreadingHTTPServer):
    def __init__(self, address, adapter):
        self.slots = threading.BoundedSemaphore(4)
        self.adapter = adapter
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        def expire():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(TIMEOUT + 5, expire)
        try:
            request.settimeout(10)
            timer.start()
            super().process_request_thread(request, address)
        finally:
            timer.cancel()
            self.slots.release()

    def handle_error(self, request, address):
        # Socket disconnects and timeouts may happen while reading transport headers.
        if not isinstance(sys.exc_info()[1], (OSError, TimeoutError)):
            super().handle_error(request, address)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--routes", type=Path, default=Path("/routes"))
    parser.add_argument("--journal", type=Path, default=Path("/journal/module-events.sqlite"))
    parser.add_argument("--bind", default=os.getenv("EDGE_MODEL_BIND", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=8134)
    args = parser.parse_args()
    # Reconciliation has a single owner per source volume, including overlapping restarts.
    with writer_lock(args.journal.parent):
        journal = ModuleJournal(args.journal)
        try:
            with Server((args.bind, args.port), Adapter(args.routes, journal)) as server:
                server.serve_forever()
        finally:
            journal.close()
