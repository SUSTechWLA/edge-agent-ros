"""Short, observation-independent choices through the existing Ollama adapter."""
from dataclasses import dataclass
from hashlib import sha256
import json
import time
from urllib.parse import urlsplit

from edge_contracts.descriptor import binding
from edge_contracts.errors import Refused, failure
from edge_contracts.model_receipt import ModelReceiptError, ollama_chat_content
from edge_contracts.skill_effect import nonphysical_tool
from edge_contracts.trace_content import encoded

if __package__:
    from . import planning
    from .kernel.read_authority import unique_fields
else:
    import planning
    from kernel.read_authority import unique_fields


VERSION = "1.1.1"
PROMPT = ('从用户请求中按出现顺序提取工具编号。明确要求的每个项目对应一个编号。'
          '举例，若温度是0，照度是1，询问‘测一测照度’回答{"tools":[1]}，'
          '询问‘先查照度，再查温度’回答{"tools":[1,0]}。无法确定或含动作请返回空列表。')


def refuse(reason):
    return failure(Refused, "阶段语义选择不可用，请核对本站只读配置和目标。",
                   "duplex." + reason, "planner")


def check_local(profile):
    # Stage mode is opt-in and uses a local deployment chosen by the operator.
    # Reject the repository's shared cloud-routing adapter and aliases.
    url = urlsplit(profile.get("url") or "")
    if (profile.get("protocol") != "ollama" or url.scheme != "http"
            or url.hostname not in ("127.0.0.1", "::1", "localhost")
            or url.username is not None or url.password is not None or url.port in (None, 8134)
            or url.path not in ("", "/") or url.query or url.fragment
            or not profile.get("model", "").startswith("qwen") or "cloud" in profile["model"].lower()):
        raise refuse("local_required")


@dataclass(frozen=True)
class Intent:
    digest: str
    provider: str
    names: tuple


def catalog(caps, world):
    names = sorted(set(world.topics.values()) & caps.keys())
    return [name for name in names if caps[name]["effect"] == "read" and not caps[name]["parameters"]
            and nonphysical_tool(caps[name]) and "_soft" not in caps[name]
            and not caps[name].get("draining") and caps[name].get("status") not in
            ("offline", "unavailable", "draining")]


def select(text, caps, profile, world, trace, *, prior=None, request=None):
    check_local(profile)
    names = catalog(caps, world)
    if not names or not set(world.read_scope(text, caps) or ()).issubset(names):
        raise refuse("unsupported")
    options = [{"id":i, "name":name, "aliases":[term for term, item in world.topics.items() if item == name]}
               for i, name in enumerate(names)]
    context = {"tools":options, "request":text}
    digest = sha256(encoded([VERSION, profile, context, [binding(caps[name]) for name in names]])).hexdigest()
    if prior is not None:
        if prior.digest != digest:
            raise refuse("changed")
        return prior

    schema = {"type":"object", "properties":{"tools":{"type":"array","maxItems":min(16,len(names)),
              "items":{"type":"integer","enum":list(range(len(names)))}}},
              "required":["tools"],"additionalProperties":False}
    short = {**profile, "options":{**profile["options"],
             "num_predict":min(64, profile["options"].get("num_predict",64))},
             "timeout_s":min(profile.get("timeout_s", 15), 15)}
    started = time.monotonic()
    metrics = {}

    def send(url, body, timeout):
        reply = (request or planning.local_http_json)(url, body, timeout)
        try:
            content = ollama_chat_content(reply, profile["model"], require_done=True,
                                          require_model=True, require_stop=True)
            json.loads(content, object_pairs_hook=unique_fields)
        except ModelReceiptError as exc:
            reason = "model_mismatch" if exc.code == "planner.ollama_model_mismatch" else "incomplete"
            raise refuse(reason) from exc
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            raise refuse("invalid_selection") from exc
        for key in ("load_duration","prompt_eval_duration","eval_duration","prompt_eval_count","eval_count"):
            if type(reply.get(key)) is int and reply[key] >= 0:
                metrics[key] = reply[key]
        return reply

    provider, answer = planning.model_proposal(context, schema, "planner.duplex", {}, trace, short,
                                                world.guarded_request(send), prompt_text=PROMPT)
    elapsed = time.monotonic()-started
    if trace:
        trace("duplex.inference", dict(layer="planner", module="duplex", version=VERSION, digest=digest,
                                       elapsed_ms=round(elapsed*1000,3), **metrics))
    if elapsed > short["timeout_s"]:
        raise refuse("timeout")
    if (type(answer) is not dict or set(answer) != {"tools"} or type(answer["tools"]) is not list
            or not 1 <= len(answer["tools"]) <= min(16,len(names))
            or any(type(i) is not int or not 0 <= i < len(names) for i in answer["tools"])
            or len(set(answer["tools"])) != len(answer["tools"])):
        raise refuse("invalid_selection")
    return Intent(digest, provider, tuple(names[i] for i in answer["tools"]))
