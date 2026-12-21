"""Validation and identity of user-supplied, independently authorized stages (SDD-138)."""
import re

from edge_contracts.skill_workflow import canonical_digest


def validate_stages(values, minimum=2):
    if type(values) is not list or not minimum <= len(values) <= 16:
        raise ValueError(f"阶段数量须为 {minimum}–16")
    stages = []
    for value in values:
        if (type(value) is not str or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", value)
                or not 1 <= len(value.strip()) <= 4096):
            raise ValueError("每个阶段须为 1–4096 字符的独立目标，不接受控制字符")
        stages.append(value.strip())
    if sum(map(len, stages)) > 16384:
        raise ValueError("阶段目标总长度不能超过 16384 字符")
    return stages


def valid_route_binding(value):
    return (type(value) is dict and set(value) == {"scope_sha256", "request_sha256"}
            and all(type(d) is str and re.fullmatch("[a-f0-9]{64}", d) for d in value.values()))


def initial(stages, text, *, route_binding=None):
    stages = validate_stages(stages)
    if text != stages[0]:
        raise ValueError("任务原文须与首个阶段一致")
    record = dict(stages=stages, revision=0, active=0, epoch=0, original_sha256=canonical_digest(stages))
    if route_binding is not None:
        if not valid_route_binding(route_binding):
            raise ValueError("无效的阶段授权绑定")
        record["route_binding"] = dict(route_binding)
    return record


def valid(record, text):
    if "route_binding" in record and not valid_route_binding(record["route_binding"]):
        return False
    if set(record) - {"route_binding"} != {"stages", "revision", "active", "epoch", "original_sha256"}:
        return False
    try:
        stages = validate_stages(record["stages"])
    except ValueError:
        return False
    return (stages == record["stages"] and text == stages[0]
            and all(type(record[key]) is int for key in ("revision", "epoch", "active"))
            and 0 <= record["revision"] <= record["epoch"] and 0 <= record["active"] < len(stages)
            and isinstance(record["original_sha256"], str) and re.fullmatch("[0-9a-f]{64}", record["original_sha256"])
            and (record["revision"] > 0 or record["original_sha256"] == canonical_digest(stages)))


def position(sequence):
    """Only include the position in events, never duplicate unreached user goals."""
    return {key: sequence[key] for key in ("revision", "active", "epoch")}
