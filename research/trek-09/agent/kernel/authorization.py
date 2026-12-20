"""Kernel admission for pinned follow-ups, side effects and execution budgets."""
import os
import re
import time
import unicodedata
import hashlib
import json
from pathlib import Path

from edge_contracts.errors import Refused, Unavailable, failure
from edge_contracts.descriptor import binding


_ID = re.compile(r"derived\.[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


def check_id(key):
    if not isinstance(key, str) or len(key) > 64 or not _ID.fullmatch(key):
        raise ValueError("id must be derived.<snake_name>, up to 64 characters")
    return key


def approved_read_tool(caps, pin):
    cap = caps.get(pin["id"])
    if cap is None:
        raise failure(Unavailable, "已授权的只读声明尚未挂载，等待恢复原绑定",
                      "planner.approved_binding_unavailable", "registry")
    if cap["version"] != pin["version"] or cap.get("effect") != "read" or "derived" not in cap or cap.get("endpoint"):
        raise failure(Refused, "已授权的本地只读声明或版本未挂载，需复核发布记录",
                      "planner.approved_binding_unavailable", "registry")
    return cap


def is_interrogative_request(text):
    request = unicodedata.normalize("NFKC", text).strip().rstrip("。.!！")
    return bool(re.search(
        r"[?？]$|(?:吗|么|呢|了没|了没有)$|(?:^|[\s，,])(?:请问\s*)?(?:有没有|能否|可否|是否(?:已经?)?|是不是(?:已经?)?)|"
        r"([\u4e00-\u9fff]{1,2})不\1|^(?:have\s+we|are\s+we|did\s+we|is\s+the\s+robot|has\s+the\s+robot)\b",
        request, re.I,
    ))


def requires_motion_confirmation(text):
    return bool(re.search(r"(?:等(?:待)?|待)(?:我|我们|本人|操作员|人工)?(?:先)?(?:确认|同意|批准|下令)|"
                          r"(?:确认|批准|同意)(?:之后|以后|后|完毕|再)(?:再)?(?:出发|前往|去|移动|开|走)|"
                          r"\b(?:wait\s+for\s+(?:my\s+|operator\s+)?(?:confirmation|approval)|until\s+I\s+confirm)\b",
                          text, re.I))


def require_effect_allowed(cap, text):
    if cap.get("effect") != "read" and requires_motion_confirmation(text):
        raise failure(Refused, "尚待操作员确认，未派发动作", "planner.confirmation_required", "planner")
    if cap.get("effect") != "read" and is_interrogative_request(text):
        raise failure(Refused, "询问未授权执行动作", "planner.query_read_only", "planner")
    if cap["effect"]!="read" and re.search(
            r"不要|禁止|严禁|请勿|切勿|别去|别动|(?:^|[，,。；;\s])(?:请|麻烦)?(?:先)?别(?:把|探索|扫描|建图)|"
            r"不能|不得|不许|\b(?:not|never|unless|if)\b|如果|除非", text, re.I):
        raise Refused("含否定或条件的执行请求需要明确后再派发")


def direct_tool_grants(policy_path):
    if not policy_path:
        return None
    try:
        policy_file = Path(policy_path)
        policy = json.loads(policy_file.read_bytes())
        if "commissioned_direct_tools" not in policy:
            return None
        grants = policy["commissioned_direct_tools"]
        if isinstance(grants, str):
            grants = json.loads((policy_file.parent / grants).read_bytes())
        if not isinstance(grants, dict) or not all(
                isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) for digest in grants.values()):
            raise ValueError("invalid commissioned_direct_tools")
        return grants
    except (OSError, ValueError, AttributeError) as exc:
        raise failure(Unavailable, "无法核对本站直达工具的部署许可", "planner.direct_policy_unavailable", "deployment") from exc


def require_direct_tool(name, cap, grants):
    if (not cap or not cap.get("endpoint") or cap.get("draining") or "_physical" in cap or "_soft" in cap
            or cap.get("effect") not in ("read", "idempotent") or not grants or grants.get(name) != binding(cap)):
        raise failure(Unavailable, f"直达工具 {name} 缺少可用的原许可绑定",
                      "planner.direct_binding_unavailable", "deployment")


def goal_motion_grants_bytes():
    path = os.environ.get("EDGE_FEEDBACK_GOAL_MOTION_GRANTS")
    if not path:
        return b""
    with Path(path).open("rb") as stream:
        data = stream.read(16385)
    if not data or len(data) > 16384:
        raise ValueError("invalid goal motion grant file")
    return data


def station_motion_grant(text, goal_tool):
    """Optional deployment grant for a narrowly scoped goal; unrelated utterances grant nothing."""
    data = goal_motion_grants_bytes()
    if not data:
        return None
    rules = json.loads(data)
    if rules["version"] != 1 or not isinstance(rules["goals"],dict):
        raise ValueError("invalid goal motion grants")
    rule = rules["goals"].get(goal_tool)
    if rule is None or not re.fullmatch(rule["request_pattern"], text.strip(), re.I):
        return None
    if (not isinstance(rule["tools"],list) or not rule["tools"]
            or not all(isinstance(k,str) for k in rule["tools"])
            or set(rule["requires_evidence"]) != {"tool","field"}):
        raise ValueError("invalid goal motion grant")
    return {**rule,"digest":hashlib.sha256(data).hexdigest()}


def has_placement_receipt(task, grant):
    pre = grant["requires_evidence"]
    return any(s["tool"] == pre["tool"] and s.get("status") == "SUCCEEDED"
               and s.get("operation_id") == f"{task['id']}/step/{i}"
               and s.get("feedback",{}).get("station_grant") == grant["digest"]
               and (s.get("evidence") or {}).get(pre["field"]) is True
               for i,s in enumerate(task["steps"],1))


def explicit_motion_request(text):
    """Independently catch direct movement commands if a model proposes a partial read."""
    for clause in re.split(r"[,，。;；!！?？\n]|然后|接着|并且?|同时|随后|再|\band(?:\s+then)?\b|\bthen\b",
                           text, flags=re.I):
        body_motion = re.match(
            r"\s*(?:(?:请|麻烦|先|你可以|你来)\s*)*"
            r"(?:(?:控制|让|使|驱动)\s*)?(?:小车|底盘|机器人|无人机|机器狗)\s*"
            r"(?:(?:自主|自动|缓慢|低速)\s*)?"
            r"(?:移动|换位|挪动|行驶|转向)(?!方向|距离|速度|角度|状态|记录|能力|功能)",
            clause)
        if body_motion:
            return True
        imperative = re.match(
            r"\s*(?:(?:请|麻烦|先|并|再|让|将|把|控制|让你|机器人|小车|无人机|机器狗|底盘|你)\s*)*"
            r"(?:(?:往|向|朝)(?:前|后|左|右)(?:方|边)?(?:移|行|开|走|退|转)|"
            r"(?:前进|后退|左转|右转|起飞|降落)(?!方向|标志|标识|距离|速度|角度|高度)|"
            r"导航到|移动到|驶向|驶到|开到|走到|前往|去往|去(?!除|噪|掉|重)|(?:移动|挪动|转动)(?:一下|底盘|机器人)|"
            r"(?:开启|启动)(?:电机|马达|底盘)|(?:please\s+)?(?:move|drive|fly|walk|go)\s+"
            r"(?:forward|backward|back|to|toward|left|right)\b|(?:please\s+)?(?:turn|rotate)\s+(?:left|right)\b)",
            clause, re.I)
        if imperative:
            return True
    return False


def retry_exhausted(attempts):
    return attempts > int(os.getenv("EDGE_RETRY_LIMIT", "7"))


def step_timed_out(step):
    elapsed = time.time() - step.get("resumed_at", step["started_at"])
    return elapsed > float(os.getenv("EDGE_STEP_TIMEOUT", "1800"))
