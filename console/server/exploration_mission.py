"""Simulation workbench projection and operator decision proxy."""

import http.client
import json
import os
import re
from urllib.parse import urlencode, urlsplit


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_DECISION_BYTES = 4096


def _task_id(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def _target():
    value = os.environ.get("EDGE_SURVEY_URL", "")
    try:
        endpoint = urlsplit(value)
        endpoint.port
    except ValueError:
        return None
    if (endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.path not in {"", "/"}
            or endpoint.query or endpoint.fragment or endpoint.username or endpoint.password):
        return None
    return endpoint


def _relay(handler, endpoint, method, suffix, body=None, *, maximum=MAX_RESPONSE_BYTES, cache=False):
    connection_cls = (http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection)
    connection = connection_cls(endpoint.hostname, endpoint.port, timeout=3)
    try:
        headers = {"Accept": "application/json"}
        if cache and len(handler.headers.get("If-None-Match", "")) <= 160 and handler.headers.get("If-None-Match"):
            headers["If-None-Match"] = handler.headers["If-None-Match"]
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, suffix, body=body, headers=headers)
        response = connection.getresponse()
        if cache and response.status == 304:
            handler.send_response(304)
            handler.end_headers()
            return
        payload = response.read(maximum + 1)
        if len(payload) > maximum:
            raise ValueError("exploration response too large")
        content = json.loads(payload)
        if not isinstance(content, dict):
            raise ValueError("invalid exploration response")
        etag = response.getheader("ETag", "")
        if cache and response.status == 200 and re.fullmatch(r'(?:W/)?"[a-zA-Z0-9_:.+-]{1,144}"', etag):
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(payload)))
            handler.send_header("ETag", etag)
            handler.send_header("Cache-Control", "private, no-cache")
            handler.end_headers()
            handler.wfile.write(payload)
            return
    except (OSError, ValueError, http.client.HTTPException):
        handler.respond(502, {"code": "exploration.provider_unavailable", "error": "探索服务暂不可用"})
        return
    finally:
        connection.close()
    handler.respond(response.status, content)


def _deployment(handler, *, write=False):
    env = handler.observer.environment
    hardware_allowed = env == "hardware" and os.environ.get("EDGE_ALLOW_HARDWARE_SURVEY") == "1"
    if env != "simulation" and not hardware_allowed:
        return None
    if write and os.environ.get("EDGE_CONSOLE_OBSERVE_ONLY") == "1":
        return None
    return _target()


def read_mission(handler, params):
    endpoint = _deployment(handler)
    if endpoint is None:
        handler.respond(404, {"code": "exploration.disabled", "error": "此站点未开放仿真探索工作台"})
        return
    query = ""
    if params == {"view": ["published"]}:
        query = "?view=published"
    elif params:
        ids = params.get("task_id", [])
        if set(params) != {"task_id"} or len(ids) != 1 or not _task_id(ids[0]):
            handler.respond(400, {"code": "exploration.task_id_invalid", "error": "请提供一个有效任务 ID"})
            return
        query = "?" + urlencode({"task_id": ids[0]})
    _relay(handler, endpoint, "GET", "/status" + query)


def scan_session(handler, params, *, write=False):
    endpoint = _target()
    if endpoint is None:
        handler.respond(503 if write else 200, {"schema_version":1, "sessions":[], "active_scan_id":None,
                                               "code":"scan.unconfigured"})
        return
    if write:
        if _deployment(handler, write=True) is None:
            handler.respond(403, {"code":"scan.observe_only", "error":"本站仅允许查看扫描会话"})
            return
        raw = handler.json_request_body(2048)
        if raw is None:
            return
        try:
            command = json.loads(raw)
            if (not isinstance(command, dict) or set(command) != {"action","scan_id","operation_id"}
                    or command["action"] not in ("start","pause","resume","end")
                    or not isinstance(command["scan_id"],str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}",command["scan_id"])
                    or not isinstance(command["operation_id"],str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}",command["operation_id"])):
                raise ValueError
        except (ValueError, TypeError):
            handler.respond(400, {"code":"scan.invalid_command", "error":"扫描操作或身份无效"})
            return
        _relay(handler, endpoint, "POST", "/scan-session", raw)
        return
    keys = set(params)
    valid = (keys in (set(), {"id"}, {"id","tile_x","tile_y"}, {"id","view"})
             and all(len(values) == 1 for values in params.values())
             and ("id" not in params or _task_id(params["id"][0]))
             and ("view" not in params or params["view"][0] in ("local","overview"))
             and all(re.fullmatch(r"-?(?:0|[1-9]\d{0,8})", params[k][0]) for k in keys & {"tile_x","tile_y"}))
    if not valid:
        handler.respond(400, {"code":"scan.invalid_query", "error":"扫描会话或地图块坐标无效"})
        return
    query = "?" + urlencode({k:v[0] for k,v in params.items()}) if keys else ""
    _relay(handler, endpoint, "GET", "/scan-session" + query, cache=True)


def decide(handler):
    endpoint = _deployment(handler, write=True)
    if endpoint is None:
        handler.respond(403, {"code": "exploration.observe_only", "error": "此站点未开放异常处理"})
        return
    origin = handler.headers.get("Origin")
    if origin:
        try:
            parsed = urlsplit(origin)
            valid_origin = parsed.scheme in {"http", "https"} and parsed.netloc == handler.headers.get("Host")
        except ValueError:
            valid_origin = False
        if not valid_origin:
            handler.respond(403, {"code": "exploration.origin_mismatch", "error": "当前页面来源无权处理异常"})
            return
    try:
        if handler.headers.get_content_type() != "application/json":
            raise ValueError("expected JSON")
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_DECISION_BYTES:
            raise ValueError("invalid request length")
        body = json.loads(handler.rfile.read(length))
        if (not isinstance(body, dict) or set(body) != {"task_id", "anomaly_id", "decision"}
                or not _task_id(body["task_id"]) or not _task_id(body["anomaly_id"])
                or body["decision"] not in ("skip", "retry")):
            raise ValueError("invalid decision")
    except (ValueError, OSError):
        handler.respond(400, {"code": "exploration.decision_invalid", "error": "异常处理请求无效"})
        return
    _relay(handler, endpoint, "POST", "/intervene", json.dumps(body).encode("utf-8"))
