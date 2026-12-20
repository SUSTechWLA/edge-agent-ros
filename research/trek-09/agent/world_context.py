"""SDD-113. Task-local consumer of trusted, read-only world.observe receipts."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import time
import uuid

from edge_contracts.errors import Refused, OutcomeUnknown, failure
from edge_contracts.service_directory import PluginUnavailable
from edge_contracts.trace_content import encoded
from edge_contracts.world import (MAX_FACTS, SERVICE, VERSION, check_fact, integer, key,
                                  project_world, requirements_for)
if __package__:
    from . import runtime_plugins
    from .tracing import current_exchange_context, exchange
else:
    import runtime_plugins
    from tracing import current_exchange_context, exchange


def _reject(code, message, details=None):
    return failure(Refused, message, "planner.world_"+code, "planner", details)


def _requirements(groups):
    return [dict(entity_id=k[0],predicate=k[1],modalities=list(v)) for k,v in sorted(groups.items())]


# Read-only site vocabulary is deliberately narrow. Unconsumed clauses must
# not disappear when the model returns a plausible plan for just one target.
_READ_WORD = re.compile(
    r"[\s，,、。.!！?？]|请问|麻烦|谢谢|帮忙|请|帮我|给我|我想知道|想知道|告诉我|报给我|显示|列出|呈现|汇报|"
    r"读取|读数|检查|查询|核对|查看|看看|查|读|看|测量|测|报|一下子|一下|当前|现在|所在点|这里|这儿|"
    r"这个|此处|工位|地点|此时|大概|地面|数值|是多少|多少|有多高|多高|如何|怎样|的|呀|吧|吗|"
    r"可否|能否|可以|把|先|之后|接下来|接着|然后|再|同时|一起|以及|还有|并且|和|与|跟|都|"
    r"列在前面|放在后面|(?:please|check|read|show|and|then|both|me|the|current|value)\b")


def _read_words_only(fragment):
    i = 0
    while i < len(fragment):
        token = _READ_WORD.match(fragment,i)
        if not token:
            raise _reject("clarify","有未识别的查询条件，请逐项说明要读取的项目。")
        i = token.end()


def _unmet(snapshot, required):
    got = {(entity["entity_id"], fact["predicate"]):fact["modalities"]
           for entity in snapshot["entities"] for fact in entity["facts"]}
    flagged = {key(issue) for issue in snapshot["issues"]}
    unmet = {}
    for k, modes in required.items():
        missing = sorted(set(modes)-set(got.get(k, [])))
        if k in flagged or missing:
            unmet[k] = missing or modes
    return unmet


class WorldSession:
    """One planning attempt. The injected reader must be read-only, trusted and bounded."""
    def __init__(self, read, *, now_ms, map_revision, frame, requirements, task_id, trace_id=None,
                 max_reads=2, strict=False, min_confidence=0.5, max_skew_ms=500, guard=None, read_topics=None):
        if (not callable(read) or not callable(now_ms) or type(task_id) is not str or not task_id
                or not integer(max_reads,2) or not max_reads or type(strict) is not bool):
            raise ValueError("invalid_world_session")
        self.required = requirements_for(requirements)
        self.topics = {}
        if read_topics is not None:
            if not strict or type(read_topics) is not dict or not 1 <= len(read_topics) <= 64:
                raise ValueError("invalid_read_topics")
            for name,phrases in read_topics.items():
                if (type(name) is not str or not re.fullmatch(r"[\w.-]{1,96}",name) or
                        type(phrases) is not list or not 1 <= len(phrases) <= 16):
                    raise ValueError("invalid_read_topics")
                for phrase in phrases:
                    if (type(phrase) is not str or not 2 <= len(phrase.strip()) <= 64 or
                            phrase != phrase.strip() or phrase.casefold() in self.topics):
                        raise ValueError("ambiguous_read_topic")
                    self.topics[phrase.casefold()] = name
        self.options = dict(map_revision=map_revision, frame=frame, min_confidence=min_confidence,
                            max_skew_ms=max_skew_ms)
        project_world([], now_ms=0, **self.options)
        self.read, self.now, self.guard = read, now_ms, guard
        self.task_id, self.trace_id = task_id, trace_id or task_id
        self.max_reads, self.strict = max_reads, strict
        self.attempts, self._world = 0, None
        self._last_ms = None

    def read_scope(self,text,caps):
        """Optional station vocabulary can veto a proposal, never originate one."""
        if not self.topics:
            return None
        msg = text.casefold()
        if len(msg)>4096 or re.search(r"不要|别|不必|不需要|除外|除了|任选|其中一个|或者|还是|只要一个|\b(?:not|except|or|either)\b",msg):
            raise _reject("clarify","请直接说明需要查询哪些项目。")
        matches = []
        for term,name in self.topics.items():
            pattern = re.escape(term)
            if term.isascii():
                pattern = r"(?<![a-z0-9_])"+pattern+r"(?![a-z0-9_])"
            for found in re.finditer(pattern,msg):
                matches.append((found.start(),found.end(),name))
                if len(matches)>128:
                    raise _reject("clarify","查询项目过多，请拆分任务。")
        ordered = []
        gaps = []
        end = 0
        for start,stop,name in sorted(matches):
            if start < end:
                if name != ordered[-1]:
                    raise _reject("clarify","存在重叠的读取目标，请明确项目。")
                end = max(end,stop)
                continue
            if name not in caps or caps[name]["effect"]!="read" or caps[name]["parameters"]:
                raise _reject("unsupported","当前只读能力无法覆盖所需的全部项目。")
            gaps.append(msg[end:start])
            ordered.append(name)
            end = stop
        if not ordered or len(ordered)>16:
            raise _reject("clarify","请指定要查询的项目。")
        if ("放在后面" in msg[:end] or "列在前面" in msg[end:] or
                re.search(r"和|与|以及|还有|并且|接着|然后|接下来|同时|跟|、|\b(?:and|then)\b",msg[end:])):
            raise _reject("clarify","请按期望顺序列出完整的查询项目。")
        for gap in gaps+[msg[end:]]:
            _read_words_only(gap)
        return ordered

    def _check(self):
        if self.guard is not None:
            self.guard()
        now = self.now()
        if not integer(now) or (self._last_ms is not None and now < self._last_ms):
            raise _reject("expired","观测时钟不可用，请重新采样。")
        self._last_ms = now
        if self._world is not None:
            if now < self._world["observed_at_ms"] or now >= self._deadline:
                raise _reject("expired","提案所依赖的观测已过期，请重采。")
        return now

    def resolve(self, trace=None, *, task=None):
        for ids in (task, getattr(trace, "context", None)):
            if isinstance(ids, dict) and (
                    (ids.get("task_id") or ids.get("id") or self.task_id) != self.task_id
                    or (ids.get("trace_id") or self.trace_id) != self.trace_id):
                raise _reject("mismatch","观测会话与当前任务不一致，请按原任务号核实。")
        if self._world is not None:
            self._check()
            return deepcopy(self._world)
        if self.attempts:
            raise _reject("incomplete","本次补证已结束，需重新核实。")
        observations = []
        pending = self.required
        for attempt in range(1,self.max_reads+1):
            self.attempts = attempt
            self._check()
            rid = uuid.uuid4().hex
            query = dict(schema_version=1, task_id=self.task_id, trace_id=self.trace_id, request_id=rid,
                         operation_id="world-"+rid, attempt=attempt, map_revision=self.options["map_revision"],
                         frame=self.options["frame"], requirements=_requirements(pending))

            def read():
                request = deepcopy(query)
                ctx = current_exchange_context() or {}
                request["parent_event_id"] = ctx.get("parent_event_id")
                try:
                    rows = self.read(request)
                    if type(rows) is not list or len(rows) + len(observations) > MAX_FACTS:
                        raise ValueError("invalid_receipt_size")
                    for row in rows:
                        check_fact(row)
                        if row["modality"] not in pending.get(key(row), ()):
                            raise ValueError("unexpected_fact")
                    return deepcopy(rows)
                except (Refused, OutcomeUnknown):
                    raise
                except Exception as exc:
                    raise _reject("unavailable","观测服务不可用或回执不符合契约，未生成计划。") from exc

            rows = exchange(trace,"world",SERVICE,query,read,meta={"request_id":rid,"operation_id":query["operation_id"]})
            observations.extend(rows)
            end = self._check()
            try:
                result = project_world(observations, now_ms=end, **self.options)
            except ValueError as exc:
                raise _reject("invalid","观测无效或证据超过预算，未向模型提交。") from exc
            pending = _unmet(result,self.required)
            facts = [f for entity in result["entities"] for f in entity["facts"]]
            if any(f["predicate"]=="operation_unknown" and f["value"] is True for f in facts):
                raise failure(OutcomeUnknown,"操作结果未核实，须先按原操作号对账。","planner.operation_unknown","planner")
            if not pending:
                self._world = result
                self._deadline = min(f["expires_ms"] for f in facts)
                if trace:
                    trace("world.ready",dict(layer="world",module=SERVICE,snapshot_id=result["snapshot_id"],
                                             expires_ms=self._deadline,attempts=attempt))
                return deepcopy(result)
        reasons = {i["reason"] for i in result["issues"]}
        details = {"missing":_requirements(pending),"issues":result["issues"],"attempts":self.attempts}
        if reasons.intersection(("conflict","source_conflict","scope")):
            raise _reject("conflict","目标或来源证据冲突，请核实标识、地图和传感器。",details)
        if reasons.intersection(("expired","future","skew")):
            raise _reject("expired","采样不同步或过期，请等待新观测。",details)
        raise _reject("incomplete","缺少可信的目标观测，请补充目标标识或检查观测来源。",details)

    def guarded_request(self, request):
        """Check once more inside exchange, after persisting the request event."""
        def send(url, body, timeout):
            self._check()
            return request(url, body, timeout)
        return send

    def schema(self, schema, *, feedback=False):
        if not self.strict:
            return schema
        schema = deepcopy(schema)
        fields = {"snapshot_id":{"type":"string","enum":[self._world["snapshot_id"]]}}
        if not feedback:
            fields["disposition"]={"type":"string","enum":["execute","clarify","unsupported"]}
        for branch in schema.get("oneOf", [schema]):
            branch["properties"].update(fields)
            branch["required"].extend(fields)
        return schema

    def validate(self, answer, *, feedback=False):
        self._check()
        if not isinstance(answer,dict):
            raise _reject("invalid","模型提案格式无效。")
        if self.strict or "snapshot_id" in answer:
            if answer.get("snapshot_id") != self._world["snapshot_id"]:
                raise _reject("mismatch","模型返回了另一份观测的提案，请重新核实目标。")
        if self.strict:
            expected = {"goal","tool","args","reason","snapshot_id"} if feedback else {
                "steps","reason","disposition","snapshot_id"}
            if (set(answer) != expected or type(answer["reason"]) is not str or not answer["reason"].strip()
                    or len(answer["reason"]) > 1024):
                raise _reject("invalid","模型提案字段无效或缺少解释。")
        if not feedback:
            mode = answer.get("disposition",None if self.strict else "execute")
            if mode in ("clarify","unsupported") and answer.get("steps") == []:
                hint = "请明确目标或限制条件。" if mode=="clarify" else "当前工具无法完成全部要求。"
                raise _reject(mode,hint,{"model_reason":str(answer.get("reason",""))[:160]})
            if mode != "execute":
                raise _reject("invalid","未确认可执行的任务方案。")
            if self.strict and not answer.get("steps"):
                raise _reject("invalid","模型声称可以执行，却没有提供步骤。")


def profile_digest(profile):
    return sha256(encoded(profile)).hexdigest()


def _policy(path):
    def reject_duplicates(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate_policy_field")
        return obj

    with Path(path).open("rb") as stream:
        raw = stream.read(16_385)
    if len(raw) > 16_384:
        raise ValueError("policy_size")
    return json.loads(raw, object_pairs_hook=reject_duplicates)


def configured_world(profile, trace, task=None, *, current_profile=None):
    """Site opt-in. No automatic forwarding of sensor data to a new model route."""
    path = os.getenv("EDGE_WORLD_POLICY")
    if not path:
        return None
    ids = task or getattr(trace,"context",None) or {}
    try:
        cfg = _policy(path)
        if (type(cfg) is not dict or set(cfg)-{"read_topics"} != {"schema_version","map_revision","frame","requirements",
                "max_reads","min_confidence","max_skew_ms","profile_sha256","binding"}
                or type(cfg["schema_version"]) is not int or cfg["schema_version"] != 1
                or cfg["profile_sha256"] != profile_digest(profile)):
            raise ValueError("policy_mismatch")
        def guard():
            try:
                current = runtime_plugins.snapshot().pin(SERVICE)
                if (os.getenv("EDGE_WORLD_POLICY") != path or encoded(_policy(path)) != encoded(cfg)
                        or (current_profile is not None and profile_digest(current_profile()) != cfg["profile_sha256"])
                        or current["binding"] != cfg["binding"] or current["plugin_version"] != VERSION):
                    raise ValueError("source_changed")
                return current
            except (OSError, ValueError, PluginUnavailable, RecursionError) as exc:
                raise _reject("unavailable","观测提供者缺失、排空或已换版，请核对服务绑定。") from exc

        def read(query):
            return runtime_plugins.observe_world(guard(),query)

        if "read_topics" in cfg and not cfg["read_topics"]:
            raise ValueError("invalid_read_topics")
        session = WorldSession(read, task_id=ids.get("task_id") or ids.get("id"), trace_id=ids.get("trace_id"),
                            read_topics=cfg.get("read_topics"),
                            now_ms=lambda:time.time_ns()//1_000_000, strict=True, guard=guard,
                            **{k:cfg[k] for k in ("map_revision","frame","requirements","max_reads",
                                                  "min_confidence","max_skew_ms")})
        session.policy_sha256 = sha256(encoded(cfg)).hexdigest()
        return session
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        raise _reject("policy","观测策略缺失、无效或模型路由未经批准。") from exc
