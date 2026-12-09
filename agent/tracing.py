"""Local, versioned prompt/diagnostic contracts and bounded event content."""
import contextvars
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path


if not __package__:
    import _contract_path  # Support direct script entry points.
from edge_contracts.errors import CODE
from edge_contracts.trace_content import SECRET, clean_text, encoded, sanitized


BUILTINS = Path(__file__).with_name("contracts.json")
MAX_CONTENT = 16384
_CURRENT_EXCHANGE = contextvars.ContextVar("edge_current_exchange", default=None)


def current_exchange_context():
    ctx = _CURRENT_EXCHANGE.get()
    return dict(ctx) if isinstance(ctx, dict) else None


def artifact(value):
    raw=encoded(value)
    meta={"sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw),"encoding":"canonical-json-utf8"}
    if os.getenv("EDGE_TRACE_CONTENT","redacted")!="redacted":
        return {**meta,"mode":"metadata"}
    clean=sanitized(value)
    content=encoded(clean)
    if len(content)>MAX_CONTENT:
        return {**meta,"mode":"redacted","truncated":True,"preview":content[:MAX_CONTENT].decode("utf-8","ignore")}
    return {**meta,"mode":"redacted","truncated":False,"content":clean}


def contract(section,key):
    """Resolve one immutable snapshot per call. A bad override never erases defaults."""
    value=json.loads(BUILTINS.read_text(encoding="utf-8")).get(section,{}).get(key)
    directory=Path(os.getenv("EDGE_CONTRACT_DIR","/etc/edge/contracts"))
    field="text" if section=="prompts" else "hint"
    for path in sorted(directory.glob("*.json")):
        try:
            if path.stat().st_size>131072:
                continue
            doc=json.loads(path.read_text(encoding="utf-8-sig"))
            entry=doc[section][key]
            if (doc["schema_version"]==1 and isinstance(entry["version"],str) and
                    0<len(entry["version"])<=64 and isinstance(entry[field],str) and 0<len(entry[field])<=8192):
                value=entry
        except (ValueError,KeyError,TypeError,OSError,RecursionError):
            continue
    if not value:
        return None
    return {"id":key,"version":value["version"],"sha256":hashlib.sha256(value[field].encode()).hexdigest(),
            field:value[field]}


def diagnosis(exc, fallback, origin):
    code=getattr(exc,"code",None)
    if not isinstance(code,str) or not CODE.fullmatch(code):
        code=fallback
    item={"code":code,"origin":getattr(exc,"origin",origin),"error_type":type(exc).__name__,
          "message":clean_text(str(exc))[:1200],"catalog":contract("diagnostics",code)}
    if getattr(exc,"details",None) is not None:
        item["details"]=artifact(exc.details)
    return item


def exchange(trace, layer, module, request, invoke, *, meta=None, commit_candidate=None):
    """Persist intent before IO; a request with no receipt is meaningful after a crash."""
    if trace is None:
        return invoke()
    call_id=uuid.uuid4().hex
    common={"module":module,"layer":layer,"call_id":call_id,**(meta or {})}
    started=time.monotonic()
    req_event_id = trace(layer+".request",{**common,"artifact":artifact(request)})
    base_ctx = getattr(trace, "context", None)
    base_ctx = base_ctx if isinstance(base_ctx, dict) else {}
    meta_dict = meta if isinstance(meta, dict) else {}
    exchange_ctx = {
        k: v for k, v in {
            "task_id": base_ctx.get("task_id"),
            "trace_id": base_ctx.get("trace_id"),
            "operation_id": base_ctx.get("operation_id"),
            "call_id": call_id,
            "parent_event_id": req_event_id if isinstance(req_event_id, str) and req_event_id else None,
            "attempt_id": meta_dict.get("attempt_id") or base_ctx.get("attempt_id"),
        }.items() if isinstance(v, str) and v
    }
    token = _CURRENT_EXCHANGE.set(exchange_ctx)
    try:
        response=invoke()
    except Exception as exc:
        diagnostic=diagnosis(exc, layer+".failed",module)
        trace(layer+".error",{**common,"diagnosis":diagnostic,
                             "duration_ms":round((time.monotonic()-started)*1000,2)})
        raise
    finally:
        _CURRENT_EXCHANGE.reset(token)
    if commit_candidate is not None and response is not None:
        # Store the full candidate and its bounded trace in one task-journal transaction.
        commit_candidate(response, {**common,"outcome":"CANDIDATE","artifact":artifact(response),
                                    "duration_ms":round((time.monotonic()-started)*1000,2)})
        return response
    if layer=="tool":
        common["outcome"]="RUNNING" if response is None else "SUCCEEDED"
    trace(layer+".response",{**common,"artifact":artifact(response),
                             "duration_ms":round((time.monotonic()-started)*1000,2)})
    return response
