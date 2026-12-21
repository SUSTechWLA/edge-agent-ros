"""SDD-149. Station-owned route policy for the existing staged Agent."""
import asyncio
from http.client import HTTPConnection, HTTPException
import json
import os
import re
import time
from urllib.parse import urlsplit

from edge_contracts import duplex_retarget as policy
from edge_contracts import model_advice
from edge_contracts.model_receipt import ollama_chat_content
from edge_contracts.descriptor import binding
from edge_contracts.errors import Refused, Unavailable
from edge_contracts.scene_graph import validate_entity_binding
from edge_contracts.service_directory import PluginUnavailable
from edge_contracts.skill_catalog import load_catalog, catalog_binding
from edge_contracts.skill_workflow import canonical_digest

if __package__:
    from . import planning
    from .kernel import read_authority
else:
    import planning
    from kernel import read_authority


_CONTROL_TERMS = re.compile(r"(?:改|换|跳|删|取消|停|插|追加|前往|导航|去|回桩|充电|目标|路线|下一站)")
_COLLOQUIAL_HINT = re.compile(r"(?:扫|建图|电量|电池|进度|状态|正常|顺利|多久|多少|哪|怎么|如何|吗|呢|[?？])")
_COLLOQUIAL_PROMPT = (
    "你是自主建图机器人的只读意图分类器。判断操作员输入的中文是否为询问当前状态、"
    "建图进度、扫描范围、电量或运行情况的提问：若是提问则返回 {\"intent\":\"status\"}；"
    "若包含修改目标、路线、动作指令或无关闲聊则返回 {\"intent\":\"other\"}。"
)


def _colloquial_status_query(text: str, *, context=None) -> bool:
    """SDD-150 AC-44 / SDD-074. Lock-free local LLM disambiguation for read-only colloquial questions."""
    if (not isinstance(text, str) or not 2 <= len(text) <= 256
            or _CONTROL_TERMS.search(text) or not _COLLOQUIAL_HINT.search(text)):
        return False
    model = os.getenv("EDGE_SURVEY_ADVISOR_LOCAL", "").strip()
    raw_url = os.getenv("EDGE_SURVEY_ADVISOR_URL", "").strip()
    if not model or not raw_url:
        return False
    try:
        parsed = urlsplit(raw_url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            return False
    except ValueError:
        return False
    schema = {
        "type": "object",
        "required": ["intent"],
        "additionalProperties": False,
        "properties": {"intent": {"type": "string", "enum": ["status", "other"]}},
    }
    body = json.dumps({
        "model": model,
        "stream": False,
        "think": False,
        "keep_alive": -1,
        "format": schema,
        "options": {"temperature": 0, "num_ctx": 1024, "num_thread": 2, "num_predict": 24},
        "messages": [
            {"role": "system", "content": _COLLOQUIAL_PROMPT},
            {"role": "user", "content": text.strip()},
        ],
    }).encode("utf-8")
    conn = HTTPConnection("127.0.0.1", parsed.port, timeout=3.5)
    try:
        deadline = time.monotonic_ns() + 3_500_000_000
        headers = {"Content-Type": "application/json", **model_advice.correlation_headers(context or {})}
        conn.request("POST", "/api/chat", body, headers)
        with conn.getresponse() as res:
            if res.status != 200 or res.length is None or not 0 < res.length <= 4096:
                return False
            payload = json.loads(res.read())
        content = json.loads(ollama_chat_content(payload, model, require_done=True))
        return (time.monotonic_ns() < deadline and content == {"intent": "status"}
                and model == os.getenv("EDGE_SURVEY_ADVISOR_LOCAL", "").strip()
                and raw_url == os.getenv("EDGE_SURVEY_ADVISOR_URL", "").strip())
    except (OSError, HTTPException, ValueError, TypeError, KeyError):
        return False
    finally:
        conn.close()


def _status_proposal(request):
    """Only a bounded question reaches the existing local classifier."""
    model_advice.check(request)
    if request["role"] != "intent.status" or set(request["facts"]) != {"text"}:
        raise ValueError("model.invalid_role_facts")
    return {"status_query": _colloquial_status_query(request["facts"]["text"], context=request["context"])}


async def status_advice(request):
    """Optional model.consult@1 handler for a trusted SoftRuntime assembly."""
    return await asyncio.to_thread(_status_proposal, request)


def _enabled(engine):
    return (engine is not None and engine.async_model and engine.mode == "ahead"
            and not engine.queue.closed and not os.getenv("EDGE_FEEDBACK_POLICY")
            and read_authority.load() is None)


def _required(services):
    required = set(services) | {"verify.arrival"}
    visit = os.getenv("EDGE_PATROL_VISIT_VERIFIER")
    if visit:
        if visit != "verify.visit":
            raise Refused("巡检观察核验服务配置无效")
        required.add(visit)
    return sorted(required)


def _scope(caps):
    cap = caps.get(policy.NAVIGATION)
    if (not cap or cap.get("id") != policy.NAVIGATION or cap.get("effect") != "idempotent"
            or not cap.get("endpoint") or cap.get("accepts_entity_binding") is not True
            or cap.get("accepts_trace") is not True or cap.get("outcomes") != {"arrival": "observed_xy"}
            or any(k in cap for k in ("_physical", "_soft")) or cap.get("draining")
            or cap.get("status") in ("draining", "offline", "unavailable")):
        raise Refused("巡检导航工具当前不可用")
    if os.getenv("EDGE_PATROL_VERIFIER") != "verify.arrival" or not os.getenv("EDGE_PATROL_CATALOG"):
        raise Refused("巡检需要本站点目录及独立的到站核验")
    try:
        catalog = load_catalog(os.environ["EDGE_PATROL_CATALOG"])
        places = policy.places_from_catalog(catalog)
        group = catalog["parameters"][policy.NAVIGATION]["place"]["entity"]
        directory = catalog_binding(catalog, {"place": group})
        required = planning.verification_plan(cap, planning.runtime_plugins.load_policy())["required"]
    except (ValueError, planning.runtime_plugins.PolicyError) as exc:
        raise Refused("请检查巡检点目录与到站核验配置") from exc
    required = _required(required)
    try:
        services = planning.runtime_plugins.snapshot()
        pins = [services.pin(service) for service in required]
        if [pin["service"] for pin in pins] != required:
            raise Refused("本站核验服务绑定错误")
    except (PluginUnavailable, OSError) as exc:
        raise Refused("巡检核验服务未就绪，禁止派发") from exc
    return places, canonical_digest([policy.VERSION, directory, binding(cap), pins]), pins


def admit(journal, request, registry):
    from edge_contracts.patrol_mission import route_text

    if set(request) != {"id", "text"}:
        raise ValueError("请提供巡检任务编号与路线原文")
    if not _enabled(getattr(journal, "duplex", None)):
        raise Refused("当前站点未开放在途巡检")
    if (type(request["id"]) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,87}", request["id"])):
        raise ValueError("巡检任务编号须为 1 至 88 个 ASCII 字符，以字母或数字开头")
    places, scope, pins = _scope(registry())
    try:
        text = route_text(request["text"], visits=any(pin["service"] == "verify.visit" for pin in pins))
    except ValueError as exc:
        raise Refused(str(exc)) from exc
    stages = policy.patrol_stages(text, places)
    pin = dict(scope_sha256=scope, request_sha256=canonical_digest(request))
    return journal.create(request["id"], stages[0], sequence=stages, route_binding=pin)


def reply(journal, request, registry):
    policy.validate_request(request)
    engine = getattr(journal, "duplex", None)
    if not _enabled(engine):
        raise Refused("当前站点未开放在途对话")
    current = journal.get(request["id"])
    pin = ((current or {}).get("sequence") or {}).get("route_binding")
    places, scope = (), None
    # Handover advice needs no live station catalog and has no route authority.
    # Keep the original journal's identity and request replay constraints.
    stop = policy.stop_requested(request["text"])
    if pin and not stop:
        try:
            places, scope, _ = _scope(registry())
        except (Refused, Unavailable, ValueError, OSError):
            # Even an old receipt must be redacted during withdrawal.
            pass

    def withdrawn():
        return dict(decision="refused", code="route_unavailable",
                    detail="巡检点、工具或核验配置已变化，请核对原任务。")

    colloquial_status = False
    consult = None
    if not pin and current and not stop:
        probe = policy.decide(
            {"id": request["id"], "trace_id": request["trace_id"], "state": "RUNNING"},
            request, (), patrol=False,
        )
        if (probe.get("code") == "duplex.fixed_task" and len(request["text"]) <= 256
                and not _CONTROL_TERMS.search(request["text"]) and _COLLOQUIAL_HINT.search(request["text"])):
            def consult(call_id):
                nonlocal colloquial_status
                context = dict(task_id=request["id"], trace_id=request["trace_id"],
                               request_id=request["request_id"], call_id=call_id)
                question = model_advice.request("intent.status", context, {"text": request["text"]},
                                                revision=0, timeout_ms=3500)
                proposal = _status_proposal(question)
                colloquial_status = (proposal["status_query"] and time.monotonic_ns() < question["expires_ns"]
                                     and _enabled(engine))

    def classify(task):
        authority = (task.get("sequence") or {}).get("route_binding")
        admitted = bool(authority and authority == pin and scope == authority["scope_sha256"])
        if stop:
            return policy.decide(task, request, (), patrol=False)
        if authority and not admitted:
            return withdrawn()
        out = policy.decide(task, request, places, patrol=admitted)
        if (colloquial_status and not admitted and out.get("code") == "duplex.fixed_task"
                and engine is getattr(journal, "duplex", None) and not engine.queue.closed):
            return policy.decide(task, {**request, "text": "现在进度怎么样？"}, places, patrol=False)
        return out

    if stop:
        if __package__:
            from . import stop_handover
        else:
            import stop_handover
        return stop_handover.reply(journal, request, classify)

    result, change = journal.dialogue(request, classify, consult=consult)
    if change:
        engine.changed(change)
    if pin and scope != pin["scope_sha256"]:
        return {**withdrawn(), **{key: request[key] for key in ("id", "trace_id", "request_id")}}
    if not pin:
        result.pop("sequence", None)
    return result


def route_plan(engine, caps, pin, text, trace):
    """Only the registered single navigation plan can satisfy one station."""
    places, scope, pins = _scope(caps)
    if not _enabled(engine) or scope != pin["scope_sha256"] or not text.startswith("前往") or text[2:] not in places:
        raise Refused("站点或路线绑定已变化，未开始新阶段")
    nav = {policy.NAVIGATION: caps[policy.NAVIGATION]}
    expected = {"tool":policy.NAVIGATION, "args":{"place":text[2:]}}
    if planning.local_plan(text, nav) != [expected]:
        raise Refused("巡检点未精确匹配本站导航工具")
    provider, steps = planning.plan(text, nav, trace, use_skills=False)
    if (provider != "local" or len(steps) != 1 or any(steps[0].get(k) != v for k,v in expected.items())
            or _required(steps[0]["verification"]["required"])
            != [item["service"] for item in pins]):
        raise Refused("巡检阶段的导航或核验契约不匹配")
    steps[0]["verification"] = dict(required=[item["service"] for item in pins], pins=[], decisions=[],
                                    outcomes=dict(nav[policy.NAVIGATION].get("outcomes", {})))
    steps[0]["route_scope"] = scope
    return provider, steps


def validate_result(task, step, result):
    """Compare the bound witnesses before committing any station, including the last."""
    from edge_contracts.patrol_mission import require_completion
    try:
        require_completion(task, step, result)
    except ValueError as exc:
        raise Refused("巡检到站与核验记录不一致，已阻断后续动作") from exc


def validate_pending(engine, step, sequence=None):
    """Recheck persisted pending work. Issued effects reconcile under their original ID."""
    pin = (sequence or {}).get("route_binding")
    if not pin and "route_scope" not in step:
        return
    if not pin or not _enabled(engine) or step.get("route_scope") != pin["scope_sha256"]:
        raise Refused("巡检步骤与原任务授权不一致")
    places, scope, pins = _scope(engine.registry())
    active = sequence["active"]
    text = sequence["stages"][active]
    check = step.get("verification")
    if (scope != pin["scope_sha256"] or step.get("sequence_stage") != active
            or not text.startswith("前往") or text[2:] not in places
            or step.get("tool") != policy.NAVIGATION or step.get("args") != {"place": text[2:]}
            or type(check) is not dict or check.get("outcomes") != {"arrival": "observed_xy"}
            or check.get("required") != [p["service"] for p in pins]
            or check.get("decisions") != [] or check.get("pins") not in ([], pins)
            or any(k in step for k in ("physical_pin", "soft_pin", "program", "stage_read", "operation_id"))):
        raise Refused("巡检目标或核验条件已变化，禁止新派发")
    arrival = next(p for p in pins if p["service"] == "verify.arrival")
    try:
        facts = planning.runtime_plugins.observe_world(
            arrival, dict(schema="edge.patrol_preflight.v1", place=text[2:]))
    except (PluginUnavailable, OSError, ValueError) as exc:
        raise Refused("巡检点地图预检不可用，禁止新派发") from exc
    if (type(facts) is not dict or facts.get("ready") is not True or facts.get("place") != text[2:]
            or not _enabled(engine) or _scope(engine.registry())[1] != scope):
        raise Refused("未核实巡检点与当前地图的绑定，禁止新派发")
    try:
        selection = validate_entity_binding(facts.get("entity_binding"))
    except ValueError as exc:
        raise Refused("巡检点地图绑定不完整，禁止新派发") from exc
    if selection["label"] != text[2:] or step.get("entity_binding", selection) != selection:
        raise Refused("巡检点与地图选择不一致，禁止新派发")
    step["entity_binding"] = selection
    # Avoid pinning a different service between preflight and recording dispatch.
    check["pins"] = pins



def active_selection(task):
    """Expose the issued leg's map selection to the existing Survey owner check."""
    seq = task.get("sequence") or {}
    if not seq.get("route_binding") or task.get("entity_binding") is not None:
        return task
    active = seq["active"]
    steps = task.get("steps") or []
    if active != task.get("cursor") or active >= len(steps):
        return task
    step = steps[active]
    if (step.get("sequence_stage") == active
            and step.get("route_scope") == seq["route_binding"]["scope_sha256"]
            and step.get("operation_id") == f"{task['id']}/step/{active+1}"
            and step.get("entity_binding")):
        return {**task, "entity_binding": step["entity_binding"]}
    return task
