"""Project one pinned TaskProgram action into the existing journal and worker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from edge_contracts.errors import OutcomeUnknown, Refused, Unavailable, failure
from edge_contracts.program_execution import MAX_PARAMS, VERSION, actions, compile_package, scalar
from edge_contracts.skill_workflow import canonical_digest
from edge_contracts.task_acceptance import program_scope, validate_program_pass
from edge_contracts.task_program import PARAM_NAME_RE, PROGRAM_ID_RE, ProgramError
from . import acceptance, read_authority
from .authorization import require_direct_tool, require_effect_allowed


def _refuse(code, message):
    return failure(Refused, f"{code}: {message}", code, "program")


def validate_request(request, *, admission=True):
    """Validate the caller's handle only. The caller never supplies an executable IR."""
    if admission and os.getenv("EDGE_TASK_PROGRAM", "").lower().strip() not in {"on", "yes", "1", "true"}:
        raise _refuse("program.disabled", "本站未开放任务程序")
    if (not isinstance(request, dict) or set(request) != {"program_id", "version", "digest", "params"}
            or not isinstance(request["program_id"], str) or not PROGRAM_ID_RE.fullmatch(request["program_id"])
            or not isinstance(request["version"], str) or not VERSION.fullmatch(request["version"])
            or not isinstance(request["digest"], str) or not re.fullmatch("[a-f0-9]{64}", request["digest"])
            or not isinstance(request["params"], dict) or len(request["params"]) > MAX_PARAMS
            or not all(isinstance(k, str) and PARAM_NAME_RE.fullmatch(k) and scalar(v)
                       for k, v in request["params"].items())):
        raise _refuse("program.invalid_request", "请提供已安装程序的 ID、版本、摘要与有限参数")
    try:
        canonical_digest(request)
    except UnicodeError as exc:
        raise _refuse("program.invalid_request", "程序参数编码无效") from exc
    return request


def _load(request):
    folder = os.getenv("EDGE_TASK_PROGRAM_DIR", "").strip()
    if not folder:
        raise _refuse("program.unavailable", "未配置站点程序目录")
    root = Path(folder).resolve(strict=True)
    path = root / (request["program_id"] + ".program.json")
    if not path.is_file() or path.is_symlink() or path.resolve().parent != root:
        raise _refuse("program.unavailable", "未找到已安装的任务程序")
    with path.open("rb") as stream:
        data = stream.read(131073)
    if len(data) > 131072:
        raise _refuse("program.schema", "程序文件超过 128 KiB")
    package = json.loads(data, object_pairs_hook=read_authority.unique_fields)
    if (not isinstance(package, dict) or set(package) != {"program", "version", "tool_bindings"}
            or package["version"] != request["version"] or not isinstance(package["program"], dict)
            or package["program"].get("program_id") != request["program_id"]
            or canonical_digest(package) != request["digest"]):
        raise _refuse("program.binding_changed", "程序与任务批准的版本或摘要不一致")
    return package


def _matches(expected, step):
    return expected is not None and canonical_digest(expected) == canonical_digest(
        {k: step.get(k) for k in expected})


def intent_digest(task, step):
    """Detect accidental changes to the issued request before a transport retry."""
    check = step.get("verification") or {}
    return canonical_digest({
        "request": task.get("program"), "trace_id": task.get("trace_id"),
        "step": {k: step.get(k) for k in ("program", "operation_id", "tool", "args", "binding", "version")},
        "verification": {k: check.get(k) for k in ("required", "pins", "outcomes")},
    })


def verify_issued(task, step, op):
    if (step.get("operation_id") != op or step.get("status") not in ("RUNNING", "VERIFYING")
            or any(k in step for k in ("physical_pin", "soft_pin", "entity_binding", "feedback"))
            or step.get("program_intent") != intent_digest(task, step)):
        raise failure(OutcomeUnknown, "程序请求与原操作意图不符，请按原号对账", "program.history_mismatch", "program")


def _next(task, registry, program_skills):
    """Replay decisions over the committed prefix. Never invoke a provider here."""
    if (task.get("skill") is not None or task.get("entity_binding") or os.getenv("EDGE_FEEDBACK_POLICY")
            or read_authority.load() is not None or (task.get("trigger") or {}).get("read_only_tool")):
        raise _refuse("program.restricted", "当前工位或请求不允许直接调用程序")
    request = validate_request(task["program"])
    try:
        package = _load(request)
        raw = package["program"]
        skills = []
        names = {s["skill"] for s in raw["steps"] if s["kind"] == "skill"}
        if names:
            if program_skills is None or os.getenv("EDGE_SKILL_WORKFLOWS", "1").strip().lower() in {
                    "no", "false", "0", "off"}:
                raise _refuse("program.unregistered_skill", "子技能入口未启用")
            index = program_skills()
            skills = [index.lookup(name) for name in sorted(names)]
            if any(s is None for s in skills):
                raise _refuse("program.unregistered_skill", "子技能目录存在加载错误，无法确认唯一版本")
        duplicates = set()
        caps = registry(legacy_only=True, duplicate_tools=duplicates)
        rebuilt = compile_package(package["version"], raw, caps, skills=skills)
        if canonical_digest(rebuilt) != request["digest"] or duplicates.intersection(rebuilt["tool_bindings"]):
            raise _refuse("program.binding_changed", "程序、工具或子技能的绑定已变化或不唯一")
        for name in rebuilt["tool_bindings"]:
            require_direct_tool(name, caps.get(name), rebuilt["tool_bindings"])
            require_effect_allowed(caps[name], task["text"])
        stream = actions(rebuilt, request["params"], caps, skills)
        expected = next(stream, None)
        for index, step in enumerate(task["steps"][:task["cursor"]], 1):
            if (step.get("status") != "SUCCEEDED" or step.get("operation_id") != f"{task['id']}/step/{index}"
                    or step.get("program_intent") != intent_digest(task, step) or not _matches(expected, step)):
                raise _refuse("program.history_mismatch", "已执行步骤与原程序不符")
            if "goal" in step["program"]:
                validate_program_pass(task, index)
            try:
                expected = stream.send(step["evidence"])
            except StopIteration:
                expected = None
        if expected and not acceptance.enabled() and any(
                "acceptance_goal" in s["request_family"] for s in skills):
            raise _refuse("acceptance.disabled", "子技能需要逐次验收，本站未开放验收")
        return {**expected, "status": "PENDING"} if expected else None
    except ProgramError as exc:
        raise _refuse(exc.code, exc.detail) from exc
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError, Unavailable) as exc:
        # The previous action may already have succeeded. Never send its cursor
        # back to the transport retry queue because the continuation is invalid.
        raise _refuse("program.unavailable", "无法验证程序、依赖或实参") from exc


def plan(task, registry, program_skills):
    if task["cursor"] or task["steps"]:
        raise _refuse("program.history_mismatch", "程序已有执行记录，禁止重新规划")
    first = _next(task, registry, program_skills)
    if first is None:
        raise _refuse("program.no_action", "本次程序没有可执行步骤")
    handle = task["program"]
    return f"program/{handle['program_id']}@{handle['version']}", [first]


def authorize_pending(task, step, registry, program_skills):
    expected = _next(task, registry, program_skills)
    if (not _matches(expected, step) or set(step) - set(expected) - {"verification"}
            or len(task["steps"]) != task["cursor"] + 1):
        raise _refuse("program.history_mismatch", "待派发步骤与已安装程序不符")
    # A previous pin attempt may have failed before dispatch. Re-read the
    # current site policy for this still-unissued action.
    step.pop("verification", None)


def advance(task, *, registry, program_skills, services, trace):
    """Called only after verification. The next step and receipt commit atomically."""
    if task["cursor"] != len(task["steps"]):
        raise _refuse("program.history_mismatch", "程序存在未经验证的后续步骤")
    step = task["steps"][-1]
    if "goal" in step["program"]:
        scope = program_scope(task, task["cursor"])
        receipt = acceptance.judge(scope, services, trace, operation_id=step["operation_id"] + "/acceptance")
        step["program_acceptance"] = receipt
        if receipt["result"]["verdict"] != "pass":
            raise _refuse(receipt["result"]["reason_code"], "子技能验收未通过，后续步骤未派发")
    pending = _next(task, registry, program_skills)
    if pending is not None:
        task["steps"].append(pending)
