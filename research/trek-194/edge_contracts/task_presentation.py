"""Declarative task presentation JSON contract (SDD-093: edge.task_presentation.v1).

Standard-library only contract defining a safe, extensible, schema-driven JSON
response format so any tool, skill, Agent planner, or future plugin can drive
rich dynamic UI blocks inside the Console without frontend code changes.
"""
from __future__ import annotations

import math
import re
from typing import Any

from edge_contracts.scene_graph import validate_entity_binding

SCHEMA_VERSION = "edge.task_presentation.v1"

ALLOWED_TONES = frozenset({"ok", "info", "warn", "danger"})
BUILTIN_BLOCK_TYPES = frozenset({
    "stepper",
    "callout",
    "metrics",
    "gauge_list",
    "table",
    "kv_list",
    "choice_chips",
    "media",
    "text",
    "json_fallback",
})
ALLOWED_ACTION_KINDS = frozenset({
    "prefill",
    "new_task",
    "copy",
    "open_sensor",
    "switch_view",
    "clear_preview",
    "pause",
    "resume",
    "link",
})
WRITE_ACTION_KINDS = frozenset({"prefill", "new_task", "pause", "resume"})

MAX_BLOCKS = 12
MAX_STEPPER = 12
MAX_METRICS = 12
MAX_GAUGES = 12
MAX_TABLE_ROWS = 40
MAX_TABLE_COLS = 8
MAX_KV = 24
MAX_CHIPS = 12
MAX_MEDIA = 6
MAX_ACTIONS = 8
MAX_TEXT_LEN = 2000

_CUSTOM_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,47}$")
_DATA_IMG_RE = re.compile(r"^data:image/(?:png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=]{1,2800000}$")
_SAFE_LINK_RE = re.compile(r"^(?:#[A-Za-z0-9_?=&/%.-]{0,256}|/(?!/)[A-Za-z0-9_?=&/%.-]{0,256})$")
_AMBIG_RE = re.compile(r"(?:完整名称|候选|指定编号)[：:]\s*([^\n。]+)")

TOOL_LABELS = {
    "status": "读取机器人状态",
    "preview_survey_route": "只读路线试算",
    "navigate_survey_place": "语义与拓扑导航",
    "inspect": "局部坐标巡检",
    "survey_area": "自主探索建图",
    "relocalize_outdoor_pose": "全局重定位",
    "manage_scan_session": "扫描会话控制",
}

RTK_QUALITY_LABELS = {
    4: "RTK_FIXED · 厘米级固定解",
    5: "RTK_FLOAT · 浮点解",
    2: "DGPS · 差分定位",
    1: "GPS · 单点定位",
    0: "NO_FIX · 无定位解",
}

MISSING_CAPABILITY_LABELS = {
    "image": "相机图像抓拍 (image)",
    "video": "视频录制 (video)",
    "grasp": "机械臂抓取操作 (grasp)",
    "temperature": "温度/红外测量 (temperature)",
    "battery": "电池电量遥测 (battery)",
    "audio": "语音录放/广播 (audio)",
    "recognition": "车牌/人脸/仪表识别 (recognition)",
    "actuation": "外部设备开关/阀门控制 (actuation)",
    "errand": "外部购送/跑腿服务 (errand)",
    "aerial": "空中飞行越障 (aerial)",
    "communication": "外部通信呼叫 (communication)",
    "data_destruction": "受保护地图/账本销毁 (data_destruction)",
}


def explain_uncompletable_reason(detail: str) -> dict[str, str]:
    """Return structured human-readable diagnosis for refused/blocked tasks."""
    raw = (detail or "").strip()
    if "当前能力目录缺少任务要求的产物或测量：" in raw:
        tail = raw.split("：", 1)[1].strip()
        keys = [k.strip() for k in re.split(r"[、,，\s]+", tail) if k.strip()]
        readable = "、".join(MISSING_CAPABILITY_LABELS.get(k, k) for k in keys) or tail
        return {
            "category": "无法完成 · 缺少能力插件",
            "reason_short": f"缺少能力：{readable}",
            "text": f"无法完成该任务：当前站点能力目录未提供所需能力（{readable}）。系统已在规划阶段安全拦截，未派发任何底盘运动。",
            "suggestion": "核对所需能力的注册状态，或选择目录中已有的指令",
        }
    if any(tok in raw for tok in ("需要连接部署方配置的模型规划器", "规划器输出缺少合法步骤", "adapter unavailable", "当前能力无法完成此任务")):
        return {
            "category": "无法完成 · 超出当前指令范围",
            "reason_short": "规划器未提供可执行步骤",
            "text": f"无法完成该任务：{raw}。",
            "suggestion": "可修改指令，或核对规划器状态后重试",
        }
    if any(tok in raw for tok in ("未找到", "unknown_place", "不在已确认", "没有匹配", "无法识别", "无此地点")):
        return {
            "category": "无法完成 · 地图无此目标",
            "reason_short": raw[:96],
            "text": f"无法完成该任务：{raw}。当前已发布地图中未找到对应地点，本任务未派发运动。",
            "suggestion": "请在地图「2 语义地标」层点选已建图设施，或改用已确认地点名称",
        }
    if "坐标系" in raw:
        return {
            "category": "无法完成 · 坐标系不匹配",
            "reason_short": raw[:96],
            "text": f"无法完成该任务：{raw}。为防止跨坐标系误行，系统已安全拦截且未派发运动。",
            "suggestion": "局部坐标巡检请使用 odom 坐标系，或在 3D 地图上直接点击地面落点下单",
        }
    if "禁止" in raw or "不要移动" in raw:
        return {
            "category": "安全拦截 · 尊重禁动意图",
            "reason_short": "指令含禁止移动意图",
            "text": f"已按指令要求拦截本任务的运动派发：{raw}。",
            "suggestion": "如需只读查看路线或状态，可直接使用下方只读查询示例",
        }
    return {
        "category": "无法完成 · 安全边界拦截",
        "reason_short": raw[:96] or "触发能力或安全边界拦截",
        "text": f"无法完成该任务：{raw or '当前机器人能力或安全护栏不允许执行该请求，未派发任何运动。'}",
        "suggestion": "请核对失败说明后点击「修改指令重试」",
    }

MOTION_TOOLS = frozenset({
    "navigate_survey_place",
    "inspect",
    "survey_area",
    "move_to_pose",
    "relocalize_outdoor_pose",
})

_SKIP_INTROSPECT_KEYS = frozenset({
    "presentation",
    "planned_path",
    "path",
    "raw",
    "points",
    "cells",
    "cells_rle",
    "trace_id",
    "operation_id",
    "map_ref",
})


def _fin(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _clip(text: Any, limit: int = 240) -> str:
    if text is None:
        return ""
    s = str(text).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _tone(value: Any, default: str = "info") -> str:
    s = str(value or "").strip().lower()
    return s if s in ALLOWED_TONES else default


def _safe_media_src(src: Any) -> str | None:
    if not isinstance(src, str):
        return None
    s = src.strip()
    if not s:
        return None
    if s.startswith("/") and not s.startswith("//") and len(s) <= 512 and not any(ch in s for ch in ("\r", "\n", "\x00")):
        return s
    if _DATA_IMG_RE.match(s):
        return s
    return None


def _safe_link_href(href: Any) -> str | None:
    if not isinstance(href, str):
        return None
    s = href.strip()
    return s if _SAFE_LINK_RE.match(s) else None


def _safe_json_preview(value: Any, depth: int = 0) -> Any:
    if depth >= 4:
        return _clip(value, 120)
    if value is None or isinstance(value, bool):
        return value
    if _fin(value):
        return round(float(value), 6) if isinstance(value, float) else int(value)
    if isinstance(value, str):
        return _clip(value, 240)
    if isinstance(value, list):
        return [_safe_json_preview(v, depth + 1) for v in value[:16]]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in list(value.items())[:20]:
            out[_clip(k, 64)] = _safe_json_preview(v, depth + 1)
        return out
    return _clip(value, 160)


def format_provider_badge(provider: Any) -> str:
    raw = str(provider or "").strip()
    if not raw:
        return "等待规划"
    if raw == "local" or raw.startswith("local/"):
        return "0-LLM 本地确定性规划"
    if raw.startswith("skill/") or raw.startswith("skill:"):
        return "0-LLM Skill · " + raw[6:]
    if raw.startswith("planner."):
        return "0-LLM 规则护栏 · " + raw[8:]
    return "LLM 编排 · " + raw


def _step_status(status: Any) -> tuple[str, str]:
    s = str(status or "PENDING").upper()
    if s in ("SUCCEEDED", "VERIFIED"):
        return ("ok", "已核验")
    if s in ("RUNNING", "WAITING"):
        return ("active", "执行中")
    if s == "PAUSED":
        return ("warn", "已暂停")
    if s in ("BLOCKED", "FAILED", "REJECTED", "CANCELED"):
        return ("warn", "已阻断")
    return ("pending", "待执行")


def _validate_entity_binding(raw: Any) -> dict[str, str] | None:
    try:
        return validate_entity_binding(raw)
    except ValueError:
        return None


def _motion_dispatch_status(task: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    """Return 'confirmed_zero' | 'dispatched' | 'unknown' from authoritative ledger & step evidence."""
    motion_indices = [
        i for i, s in enumerate(steps)
        if bool(s.get("physical_pin")) or str(s.get("tool") or "") in MOTION_TOOLS
    ]
    state = str(task.get("state") or "PLANNING").upper()
    if not motion_indices:
        return "unknown" if state == "RECOVERY_REQUIRED" else "confirmed_zero"
    events = task.get("events") if isinstance(task.get("events"), list) else []
    dispatched_ops = {
        str(ev.get("operation_id") or "")
        for ev in events
        if isinstance(ev, dict)
        and str(ev.get("kind") or "") in ("dispatch", "tool.request", "ros.request")
        and ev.get("operation_id")
    }
    dispatched_steps = {
        ev.get("step")
        for ev in events
        if isinstance(ev, dict)
        and str(ev.get("kind") or "") in ("dispatch", "tool.request", "ros.request")
        and isinstance(ev.get("step"), int)
    }
    has_unknown = state == "RECOVERY_REQUIRED"
    for idx in motion_indices:
        s = steps[idx]
        ev = s.get("evidence") if isinstance(s.get("evidence"), dict) else {}
        st = str(s.get("status") or s.get("state") or "PENDING").upper()
        if (
            ev.get("motion_dispatched") is True
            or ev.get("motion_operation_id")
            or s.get("ros_binding") == "bound"
        ):
            return "dispatched"
        if ev.get("motion_dispatched") is False:
            continue
        op_id = str(s.get("operation_id") or "")
        if (
            op_id
            or idx in dispatched_steps
            or (op_id and op_id in dispatched_ops)
            or st != "PENDING"
        ):
            has_unknown = True
    return "unknown" if has_unknown else "confirmed_zero"


def _normalize_capabilities_map(capabilities: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if isinstance(capabilities, dict):
        items = capabilities.values() if all(isinstance(v, dict) for v in capabilities.values()) else []
        for cap in items:
            cid = str(cap.get("id") or "").strip()
            if cid:
                out[cid] = cap
        if not out and isinstance(capabilities.get("capabilities"), list):
            capabilities = capabilities["capabilities"]
    if isinstance(capabilities, list):
        for cap in capabilities:
            if isinstance(cap, dict) and cap.get("id"):
                out[str(cap["id"]).strip()] = cap
    return out


def _extract_published_places(published_places: Any, snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    places: list[dict[str, Any]] = []
    seen: set[str] = set()

    def push_place(name: Any, *, entity_id: Any = None, map_id: Any = None, map_revision: Any = None, zone_label: Any = "") -> None:
        n = _clip(name, 64)
        if not n:
            return
        key = f"{entity_id or ''}|{n}"
        if key in seen:
            return
        seen.add(key)
        entry: dict[str, Any] = {"name": n, "zone_label": _clip(zone_label, 64)}
        binding = _validate_entity_binding({
            "entity_id": entity_id,
            "label": n,
            "map_id": map_id,
            "map_revision": map_revision,
        })
        if not binding:
            return
        entry["entity_id"] = binding["entity_id"]
        entry["entity_binding"] = binding
        places.append(entry)

    if isinstance(published_places, list):
        for p in published_places[:16]:
            if isinstance(p, dict):
                status = str(p.get("status") or p.get("state") or "").lower()
                if status != "confirmed":
                    continue
                ref = p.get("map_ref") if isinstance(p.get("map_ref"), dict) else {}
                push_place(
                    p.get("name") or p.get("label"),
                    entity_id=p.get("entity_id") or p.get("id"),
                    map_id=p.get("map_id") or ref.get("id"),
                    map_revision=p.get("map_revision") or ref.get("revision"),
                    zone_label=p.get("zone_label") or "",
                )

    if not places and isinstance(snapshot, dict):
        pub = snapshot.get("publication") if isinstance(snapshot.get("publication"), dict) else {}
        pub_ref = pub.get("map_ref") if isinstance(pub.get("map_ref"), dict) else {}
        atlas = pub.get("map_atlas") if isinstance(pub.get("map_atlas"), dict) else {}
        for lm in (atlas.get("landmarks") or [])[:16]:
            if isinstance(lm, dict) and str(lm.get("status") or lm.get("state") or "").lower() == "confirmed":
                push_place(
                    lm.get("name") or lm.get("label"),
                    entity_id=lm.get("entity_id") or lm.get("id"),
                    map_id=pub_ref.get("id"),
                    map_revision=pub_ref.get("revision"),
                    zone_label=lm.get("zone_label") or "",
                )
    return places[:8]


def _derive_ready_chips(
    capabilities: Any,
    published_places: Any,
    snapshot: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Derive ready capability suggestion chips strictly from authoritative registry + published map facts."""
    caps = _normalize_capabilities_map(capabilities)
    if not caps:
        return []
    places = _extract_published_places(published_places, snapshot)
    chips: list[dict[str, Any]] = []
    status_cap = caps.get("status")
    if isinstance(status_cap, dict) and status_cap.get("effect") == "read":
        chips.append({
            "label": "查询当前位置与速度",
            "prefill": "现在速度多少？",
            "sub": "status · 只读",
            "requires_write": True,
        })
        rtk_src = ((snapshot or {}).get("sources") or {}).get("rtk") if isinstance(snapshot, dict) else None
        if isinstance(rtk_src, dict) and rtk_src.get("fresh") is True:
            chips.append({
                "label": "查询 WGS84 经纬度",
                "prefill": "查一下当前经纬度",
                "sub": "status · RTK",
                "requires_write": True,
            })
    preview_cap = caps.get("preview_survey_route")
    if isinstance(preview_cap, dict) and preview_cap.get("effect") == "read" and places:
        p0 = places[0]
        chip: dict[str, Any] = {
            "label": f"试算到 {p0['name']} 的路线",
            "prefill": f"{p0['name']}怎么走？",
            "sub": "preview_survey_route · 只读",
            "requires_write": True,
        }
        if p0.get("entity_binding"):
            chip["entity_id"] = p0["entity_binding"]["entity_id"]
            chip["entity_binding"] = dict(p0["entity_binding"])
        chips.append(chip)
    nav_cap = caps.get("navigate_survey_place")
    if isinstance(nav_cap, dict) and places:
        p0 = places[0]
        chip = {
            "label": f"前往 {p0['name']}",
            "prefill": f"前往{p0['name']}",
            "sub": p0.get("zone_label") or "navigate_survey_place",
            "requires_write": True,
        }
        if p0.get("entity_binding"):
            chip["entity_id"] = p0["entity_binding"]["entity_id"]
            chip["entity_binding"] = dict(p0["entity_binding"])
        chips.append(chip)
    for cid, cap in sorted(caps.items()):
        if len(chips) >= 4:
            break
        if cid in ("status", "preview_survey_route", "navigate_survey_place", "inspect", "survey_area"):
            continue
        if cap.get("effect") == "read" and not cap.get("parameters"):
            desc = _clip(cap.get("description") or cid, 40)
            chips.append({
                "label": desc,
                "prefill": desc,
                "sub": f"{cid} · 只读",
                "requires_write": True,
            })
    return chips[:4]


def _validate_block(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    btype = str(raw.get("type") or "").strip().lower()
    if not btype:
        return None
    title = _clip(raw.get("title"), 80)

    if btype == "stepper":
        items = []
        for item in (raw.get("items") or [])[:MAX_STEPPER]:
            if not isinstance(item, dict) or not item.get("label"):
                continue
            st = str(item.get("status") or "pending").lower()
            if st not in ("ok", "active", "warn", "pending"):
                st = "pending"
            items.append({
                "label": _clip(item.get("label"), 48),
                "sub": _clip(item.get("sub"), 80),
                "status": st,
            })
        return {"type": "stepper", "items": items} if items else None

    if btype == "callout":
        text = _clip(raw.get("text"), MAX_TEXT_LEN)
        if not text:
            return None
        out = {"type": "callout", "tone": _tone(raw.get("tone"), "info"), "text": text}
        if title:
            out["title"] = title
        return out

    if btype == "metrics":
        items = []
        for item in (raw.get("items") or [])[:MAX_METRICS]:
            if not isinstance(item, dict) or not item.get("label"):
                continue
            m: dict[str, Any] = {
                "label": _clip(item.get("label"), 64),
                "value": _clip(item.get("value", "—"), 120) or "—",
            }
            if item.get("sub"):
                m["sub"] = _clip(item.get("sub"), 96)
            if item.get("mono"):
                m["mono"] = True
            if item.get("emphasis"):
                m["emphasis"] = True
            if item.get("tone") in ALLOWED_TONES:
                m["tone"] = str(item["tone"])
            vis = item.get("visual")
            if isinstance(vis, dict) and vis.get("kind") == "compass" and _fin(vis.get("deg")):
                m["visual"] = {"kind": "compass", "deg": round(float(vis["deg"]), 1)}
            elif _fin(item.get("compass_deg")):
                m["visual"] = {"kind": "compass", "deg": round(float(item["compass_deg"]), 1)}
            items.append(m)
        if not items:
            return None
        cols = raw.get("columns")
        out = {"type": "metrics", "items": items}
        if isinstance(cols, int) and 1 <= cols <= 6:
            out["columns"] = cols
        if title:
            out["title"] = title
        return out

    if btype == "gauge_list":
        items = []
        for item in (raw.get("items") or [])[:MAX_GAUGES]:
            if not isinstance(item, dict) or not item.get("label"):
                continue
            ratio = float(item["ratio"]) if _fin(item.get("ratio")) else None
            if ratio is not None:
                ratio = max(0.0, min(1.0, ratio))
            g: dict[str, Any] = {
                "label": _clip(item.get("label"), 64),
                "value_text": _clip(item.get("value_text", "—"), 64) or "—",
                "ratio": round(ratio, 4) if ratio is not None else None,
                "tone": _tone(item.get("tone"), "info"),
            }
            if item.get("sub"):
                g["sub"] = _clip(item.get("sub"), 96)
            items.append(g)
        if not items:
            return None
        out = {"type": "gauge_list", "items": items}
        if title:
            out["title"] = title
        return out

    if btype == "table":
        cols = [_clip(c, 48) for c in (raw.get("columns") or [])[:MAX_TABLE_COLS] if str(c or "").strip()]
        rows = []
        for row in (raw.get("rows") or [])[:MAX_TABLE_ROWS]:
            if isinstance(row, list):
                cells = []
                for cell in row[: (len(cols) or MAX_TABLE_COLS)]:
                    if isinstance(cell, dict) and "text" in cell:
                        cobj = {"text": _clip(cell.get("text"), 120)}
                        if cell.get("tone") in ALLOWED_TONES:
                            cobj["tone"] = str(cell["tone"])
                        if cell.get("mono"):
                            cobj["mono"] = True
                        cells.append(cobj)
                    else:
                        cells.append({"text": _clip(cell, 120)})
                if cells:
                    rows.append(cells)
        if not cols or not rows:
            return None
        out = {"type": "table", "columns": cols, "rows": rows}
        if title:
            out["title"] = title
        return out

    if btype == "kv_list":
        items = []
        for item in (raw.get("items") or [])[:MAX_KV]:
            if not isinstance(item, dict) or not item.get("key"):
                continue
            kv: dict[str, Any] = {
                "key": _clip(item.get("key"), 64),
                "value": _clip(item.get("value", "—"), 180) or "—",
            }
            if item.get("mono"):
                kv["mono"] = True
            if item.get("tone") in ALLOWED_TONES:
                kv["tone"] = str(item["tone"])
            items.append(kv)
        if not items:
            return None
        out = {"type": "kv_list", "items": items}
        if title:
            out["title"] = title
        return out

    if btype == "choice_chips":
        items = []
        for item in (raw.get("items") or [])[:MAX_CHIPS]:
            if not isinstance(item, dict) or not item.get("label"):
                continue
            prefill = _clip(item.get("prefill") or item.get("prompt") or item.get("label"), 240)
            chip: dict[str, Any] = {
                "label": _clip(item.get("label"), 64),
                "prefill": prefill,
                "requires_write": bool(item.get("requires_write", True)),
            }
            if item.get("sub"):
                chip["sub"] = _clip(item.get("sub"), 96)
            if item.get("candidate"):
                chip["candidate"] = _clip(item.get("candidate"), 64)
            if item.get("entity_id"):
                chip["entity_id"] = _clip(item.get("entity_id"), 64)
            binding = _validate_entity_binding(item.get("entity_binding"))
            if binding is not None:
                chip["entity_binding"] = binding
                chip.setdefault("entity_id", binding["entity_id"])
            items.append(chip)
        if not items:
            return None
        out = {"type": "choice_chips", "items": items}
        if raw.get("prompt"):
            out["prompt"] = _clip(raw.get("prompt"), 140)
        if title:
            out["title"] = title
        return out

    if btype == "media":
        items = []
        for item in (raw.get("items") or [])[:MAX_MEDIA]:
            if not isinstance(item, dict):
                continue
            src = _safe_media_src(item.get("src"))
            if not src:
                continue
            m = {"src": src, "alt": _clip(item.get("alt") or "观测图像", 120)}
            if item.get("caption"):
                m["caption"] = _clip(item.get("caption"), 160)
            if item.get("meta"):
                m["meta"] = _clip(item.get("meta"), 96)
            items.append(m)
        if not items:
            return None
        out = {"type": "media", "items": items}
        if title:
            out["title"] = title
        return out

    if btype == "text":
        body = _clip(raw.get("body") or raw.get("text"), MAX_TEXT_LEN)
        if not body:
            return None
        out = {"type": "text", "body": body}
        if title:
            out["title"] = title
        return out

    if btype == "json_fallback":
        if "data" not in raw:
            return None
        out = {"type": "json_fallback", "data": _safe_json_preview(raw.get("data"))}
        if title:
            out["title"] = title
        return out

    # Custom extension block type (for frontend registerBlockRenderer plugins)
    if _CUSTOM_TYPE_RE.match(btype):
        out = {"type": btype, "data": _safe_json_preview(raw.get("data") if "data" in raw else {k: v for k, v in raw.items() if k != "type"})}
        if title:
            out["title"] = title
        return out

    return None


def _validate_map_overlay(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind != "route_preview":
        return None
    pts = []
    for p in (raw.get("points") or [])[:400]:
        if isinstance(p, (list, tuple)) and len(p) >= 2 and _fin(p[0]) and _fin(p[1]):
            pts.append([round(float(p[0]), 4), round(float(p[1]), 4)])
        elif isinstance(p, dict) and _fin(p.get("x")) and _fin(p.get("y")):
            pts.append([round(float(p["x"]), 4), round(float(p["y"]), 4)])
    if len(pts) < 2:
        return None
    out: dict[str, Any] = {
        "kind": "route_preview",
        "frame": _clip(raw.get("frame") or "", 48),
        "label": _clip(raw.get("label") or "试算路线（未派发）", 80),
        "destination_name": _clip(raw.get("destination_name") or raw.get("destinationName") or "", 64),
        "points": pts,
    }
    ref = raw.get("map_ref")
    if isinstance(ref, dict) and all(isinstance(ref.get(k), str) and ref[k].strip() for k in ("id", "revision", "frame")):
        out["map_ref"] = {k: ref[k] for k in ("id", "revision", "frame")}
    if _fin(raw.get("length_m")):
        out["length_m"] = round(float(raw["length_m"]), 3)
    elif _fin(raw.get("lengthM")):
        out["length_m"] = round(float(raw["lengthM"]), 3)
    return out


def _validate_action(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    label = _clip(raw.get("label"), 48)
    if kind not in ALLOWED_ACTION_KINDS or not label:
        return None
    style = "primary" if raw.get("style") == "primary" else "secondary"
    act: dict[str, Any] = {
        "id": _clip(raw.get("id") or kind, 48),
        "kind": kind,
        "label": label,
        "style": style,
        "requires_write": kind in WRITE_ACTION_KINDS or bool(raw.get("requires_write")),
    }
    if kind == "prefill":
        prompt = _clip(raw.get("prompt"), 400)
        if not prompt:
            return None
        act["prompt"] = prompt
        binding = _validate_entity_binding(raw.get("entity_binding"))
        if binding is not None:
            act["entity_binding"] = binding
    elif kind == "copy":
        text = _clip(raw.get("text"), 400)
        if not text:
            return None
        act["text"] = text
    elif kind == "open_sensor":
        sensor = _clip(raw.get("sensor"), 48)
        if not sensor:
            return None
        act["sensor"] = sensor
    elif kind == "switch_view":
        mode = _clip(raw.get("mode") or "chase", 24)
        act["mode"] = mode
    elif kind in ("pause", "resume"):
        if raw.get("task_id"):
            act["task_id"] = _clip(raw.get("task_id"), 96)
    elif kind == "link":
        href = _safe_link_href(raw.get("href"))
        if not href:
            return None
        act["href"] = href
    return act


def validate_presentation(raw: Any) -> dict[str, Any] | None:
    """Validate and sanitize an edge.task_presentation.v1 payload."""
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA_VERSION:
        return None
    blocks = []
    for item in (raw.get("blocks") or [])[:MAX_BLOCKS]:
        b = _validate_block(item)
        if b is not None:
            blocks.append(b)
    actions = []
    for item in (raw.get("actions") or [])[:MAX_ACTIONS]:
        a = _validate_action(item)
        if a is not None:
            actions.append(a)
    out: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "kind": _clip(raw.get("kind") or "custom", 48),
        "tone": _tone(raw.get("tone"), "info"),
        "category": _clip(raw.get("category") or "任务结果", 48),
        "engine_badge": _clip(raw.get("engine_badge") or "", 64),
        "zero_motion": bool(raw.get("zero_motion", False)),
        "title": _clip(raw.get("title") or "", 160),
        "headline": _clip(raw.get("headline") or "", 360),
        "blocks": blocks,
        "actions": actions,
    }
    overlay = _validate_map_overlay(raw.get("map_overlay"))
    if overlay is not None:
        out["map_overlay"] = overlay
    return out


def _human_key(key: str) -> str:
    k = str(key).strip()
    suffix_units = (
        ("_mps", " (m/s)"),
        ("_m", " (m)"),
        ("_s", " (s)"),
        ("_ms", " (ms)"),
        ("_pct", " (%)"),
        ("_deg", " (°)"),
        ("_c", " (°C)"),
        ("_v", " (V)"),
    )
    for suf, unit in suffix_units:
        if k.endswith(suf) and len(k) > len(suf):
            return k[: -len(suf)].replace("_", " ").strip() + unit
    return k.replace("_", " ").strip()


def introspect_evidence_blocks(evidence: Any, title: str = "结构化结果") -> list[dict[str, Any]]:
    """Deterministically convert arbitrary unknown tool evidence into clean UI blocks."""
    if not isinstance(evidence, dict) or not evidence:
        return []
    blocks: list[dict[str, Any]] = []
    metric_items: list[dict[str, Any]] = []
    kv_items: list[dict[str, Any]] = []
    gauge_items: list[dict[str, Any]] = []

    for raw_key, val in list(evidence.items())[:36]:
        if raw_key in _SKIP_INTROSPECT_KEYS or str(raw_key).startswith("_"):
            continue
        label = _human_key(str(raw_key))
        if isinstance(val, bool):
            kv_items.append({"key": label, "value": "是" if val else "否", "tone": "ok" if val else "warn"})
        elif _fin(val):
            num = float(val)
            if str(raw_key).endswith("_pct") and 0.0 <= num <= 100.0:
                gauge_items.append({
                    "label": label,
                    "value_text": f"{num:.1f}%",
                    "ratio": num / 100.0,
                    "tone": "ok" if num >= 40 else ("warn" if num >= 20 else "danger"),
                })
            else:
                text_val = f"{int(num)}" if float(num).is_integer() and abs(num) < 1e9 else f"{num:.3f}".rstrip("0").rstrip(".")
                if len(metric_items) < 4:
                    metric_items.append({"label": label, "value": text_val, "mono": True, "emphasis": len(metric_items) < 2})
                else:
                    kv_items.append({"key": label, "value": text_val, "mono": True})
        elif isinstance(val, str) and val.strip():
            s = val.strip()
            if len(s) > 120:
                blocks.append({"type": "text", "title": label, "body": _clip(s, MAX_TEXT_LEN)})
            elif len(metric_items) < 4 and len(s) <= 36:
                metric_items.append({"label": label, "value": s})
            else:
                kv_items.append({"key": label, "value": s})
        elif isinstance(val, list) and val and all(isinstance(row, dict) for row in val[:10]):
            cols = []
            for row in val[:10]:
                for ck in row.keys():
                    if ck not in cols and len(cols) < 6:
                        cols.append(str(ck))
            if cols:
                table_rows = [[_clip(row.get(c, "—"), 96) for c in cols] for row in val[:20]]
                tblock = _validate_block({"type": "table", "title": label, "columns": [_human_key(c) for c in cols], "rows": table_rows})
                if tblock:
                    blocks.append(tblock)
        elif isinstance(val, dict) and val:
            sub_pairs = [
                {"key": _human_key(str(sk)), "value": _clip(sv, 120), "mono": _fin(sv)}
                for sk, sv in list(val.items())[:8]
                if not isinstance(sv, (dict, list))
            ]
            if sub_pairs:
                blocks.append({"type": "kv_list", "title": label, "items": sub_pairs})

    ordered: list[dict[str, Any]] = []
    if metric_items:
        ordered.append({"type": "metrics", "title": title if not blocks else "", "items": metric_items})
    if gauge_items:
        ordered.append({"type": "gauge_list", "items": gauge_items})
    ordered.extend(blocks)
    if kv_items:
        ordered.append({"type": "kv_list", "items": kv_items[:MAX_KV]})
    return ordered[:6]


def _extract_candidates(task: dict[str, Any], steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def push(item: Any, *source_refs: dict[str, Any] | None) -> None:
        if not isinstance(item, dict) or not item.get("name"):
            return
        name = str(item["name"]).strip()
        key = f"{item.get('entity_id') or ''}|{name}"
        if not name or key in seen:
            return
        seen.add(key)
        refs = [r for r in (*source_refs, item.get("map_ref")) if isinstance(r, dict)]
        refs.append({"id": item.get("map_id"), "revision": item.get("map_revision")})
        matched = next((r for r in refs if r.get("id") and r.get("revision")), {})
        consistent = all(r.get(k) in (None, matched.get(k)) for r in refs for k in ("id", "revision"))
        map_id = matched.get("id") if consistent else None
        map_revision = matched.get("revision") if consistent else None
        binding = _validate_entity_binding({
            "entity_id": item.get("entity_id"),
            "label": name,
            "map_id": map_id,
            "map_revision": map_revision,
        })
        out.append({
            "name": name,
            "entity_id": item.get("entity_id"),
            "zone_label": str(item.get("zone_label") or ""),
            "ocr_text": str(item.get("ocr_text") or ""),
            "topo_distance_m": float(item["topo_distance_m"]) if _fin(item.get("topo_distance_m")) else None,
            "entity_binding": binding if (item.get("state") or item.get("status")) == "confirmed" else None,
        })

    for st in steps:
        ev = st.get("evidence") if isinstance(st.get("evidence"), dict) else {}
        ev_ref = ev.get("map_ref") if isinstance(ev.get("map_ref"), dict) else None
        dest = ev.get("destination") if isinstance(ev.get("destination"), dict) else {}
        dest_ref = dest.get("map_ref") if isinstance(dest.get("map_ref"), dict) else ev_ref
        if dest.get("state") == "ambiguous" and isinstance(dest.get("candidates"), list):
            for c in dest["candidates"]:
                push(c, ev_ref, dest_ref)
        if isinstance(ev.get("candidates"), list):
            for c in ev["candidates"]:
                push(c, ev_ref)

    if not out and isinstance(task.get("detail"), str):
        m = _AMBIG_RE.search(task["detail"])
        if m:
            for part in re.split(r"[、,，/]+", m.group(1)):
                name = part.strip()
                if name and len(name) <= 48:
                    push({"name": name})
    return out[:8]


def _build_stepper(task: dict[str, Any], steps: list[dict[str, Any]], is_error: bool) -> dict[str, Any]:
    items = [{
        "label": "意图解析",
        "sub": format_provider_badge(task.get("provider")),
        "status": "ok" if steps else ("warn" if is_error else "active"),
    }]
    for st in steps[: MAX_STEPPER - 1]:
        st_code, st_text = _step_status(st.get("status") or st.get("state"))
        tool = str(st.get("tool") or "")
        ev = st.get("evidence") if isinstance(st.get("evidence"), dict) else {}
        args = st.get("args") if isinstance(st.get("args"), dict) else {}
        label = TOOL_LABELS.get(tool, tool or "步骤")
        if tool == "status" and (st.get("status_frame") == "WGS84" or ev.get("frame") == "WGS84"):
            label = "读取 WGS84 经纬度"
        sub = ""
        if args.get("place"):
            sub = _clip(args["place"], 28)
        elif isinstance(args.get("points"), list) and args["points"]:
            p0 = args["points"][0]
            if isinstance(p0, (list, tuple)) and len(p0) >= 2 and _fin(p0[0]) and _fin(p0[1]):
                sub = f"({float(p0[0]):.2f}, {float(p0[1]):.2f}) m"
            else:
                sub = f"{len(args['points'])} 点"
        elif isinstance(ev.get("destination"), dict) and ev["destination"].get("name"):
            sub = _clip(ev["destination"]["name"], 28)
        else:
            sub = st_text
        items.append({"label": label, "sub": sub, "status": st_code})
    return {"type": "stepper", "items": items}


def task_detail_view(task, *, capabilities=None):
    """Project stored task facts into an HTTP detail view without changing the ledger."""
    if not isinstance(task, dict):
        return task
    view = dict(task)
    presentation = build_task_presentation(view, capabilities=capabilities)
    if presentation is not None:
        view["presentation"] = presentation
    return view


def build_task_presentation(
    task: dict[str, Any] | None,
    snapshot: dict[str, Any] | None = None,
    *,
    capabilities: Any = None,
    published_places: Any = None,
) -> dict[str, Any] | None:
    """Build or validate an edge.task_presentation.v1 payload for any task."""
    if not isinstance(task, dict) or not task.get("id"):
        return None
    task_id = str(task["id"])
    state = str(task.get("state") or "PLANNING").upper()
    history = [s for s in (task.get("steps") or []) if isinstance(s, dict)]
    steps = history
    query_text = _clip(task.get("text") or "", 140)
    title = f"「{query_text}」" if query_text else f"任务 {task_id}"
    retry_text = query_text
    # SDD-138. task.text identifies initial admission. A v1 card has no stage
    # binding, so neither its title nor its actions can identify the current goal.
    sequence = task.get("sequence")
    if sequence is None and any("sequence_stage" in step for step in history):
        sequence = {}  # Partial projection. The first goal is not a safe fallback.
    if sequence is not None:
        active = sequence.get("active") if isinstance(sequence, dict) else None
        stages = sequence.get("stages") if isinstance(sequence, dict) else None
        query_text = retry_text = ""
        title, steps = "阶段目标待核对", []
        if (isinstance(stages, list) and type(active) is int and 0 <= active < len(stages)
                and isinstance(stages[active], str) and stages[active].strip()):
            steps = [s for s in history if s.get("sequence_stage") == active]
            goal = stages[active].strip()
            query_text = _clip(goal, 140)
            title = f"第 {active + 1}/{len(stages)} 阶段「{query_text}」"
            # Prefill opens a new task. Never truncate the instruction or replay an issued step.
            if len(goal) <= 400 and not any(s.get("operation_id") for s in steps):
                retry_text = goal
    tools = [str(s.get("tool") or "") for s in steps]
    has_motion_tool = any(bool(s.get("physical_pin")) or str(s.get("tool") or "") in MOTION_TOOLS for s in history)
    is_error = state in ("BLOCKED", "FAILED", "REJECTED", "RECOVERY_REQUIRED")
    tone = "ok" if state == "SUCCEEDED" else ("warn" if (is_error or state == "PAUSED") else "info")
    can_pause = bool(task.get("can_pause") or state in ("PLANNING", "RUNNING", "WAITING", "BLOCKED", "RECOVERY_REQUIRED"))
    can_resume = bool(task.get("can_resume") or state == "PAUSED")
    engine_badge = format_provider_badge(task.get("provider"))
    stepper_block = _build_stepper(task, history, is_error)

    # 1. Adopt producer-provided edge.task_presentation.v1 if present in task or last step evidence
    producer_raw = None
    if sequence is None and isinstance(task.get("presentation"), dict) and task["presentation"].get("schema") == SCHEMA_VERSION:
        producer_raw = task["presentation"]
    elif sequence is None:
        for st in reversed(steps):
            ev = st.get("evidence")
            if isinstance(ev, dict) and isinstance(ev.get("presentation"), dict):
                cand = validate_presentation(ev["presentation"])
                if cand is not None:
                    producer_raw = cand
                    break
    motion_status = _motion_dispatch_status(task, history)
    if producer_raw is not None and producer_raw.get("kind") not in ("status_query", "boundary", "ambiguous", "route_preview", "motion_fault", "recovery_required") and not (is_error and motion_status != "confirmed_zero"):
        validated = validate_presentation(producer_raw)
        if validated is not None:
            if not validated["engine_badge"]:
                validated["engine_badge"] = engine_badge
            if not validated["title"]:
                validated["title"] = title
            if not any(b.get("type") == "stepper" for b in validated["blocks"]):
                validated["blocks"] = [stepper_block, *validated["blocks"]][:MAX_BLOCKS]
            validated["zero_motion"] = motion_status == "confirmed_zero"
            validated["task_id"] = task_id
            validated["state"] = state
            return validated

    # 2. Classify standard & arbitrary tasks deterministically
    status_steps = [s for s in steps if s.get("tool") == "status"]
    last_status = status_steps[-1] if status_steps else None
    preview_step = next((s for s in steps if s.get("tool") == "preview_survey_route"), None)
    nav_step = next((s for s in reversed(steps) if s.get("tool") == "navigate_survey_place"), None)
    inspect_step = next((s for s in reversed(steps) if s.get("tool") == "inspect"), None)

    is_gnss = bool(
        last_status
        and (
            last_status.get("status_frame") == "WGS84"
            or (isinstance(last_status.get("evidence"), dict) and last_status["evidence"].get("frame") == "WGS84")
        )
    )
    pure_read = bool(steps) and (sequence is None or not has_motion_tool)
    is_pure_status = pure_read and all(t == "status" for t in tools)
    is_pure_preview = pure_read and all(t == "preview_survey_route" for t in tools)
    is_compound = len(history) >= 2 and has_motion_tool

    candidates = _extract_candidates(task, steps) if is_error else []
    detail = str(task.get("detail") or "")
    is_ambiguous = is_error and (bool(candidates) or ("对应多个地点" in detail) or ("歧义" in detail))

    kind = "motion"
    category = "任务执行"
    zero_motion = False

    if is_ambiguous and motion_status == "confirmed_zero":
        kind, category, zero_motion = "ambiguous", "多目标消歧", (motion_status == "confirmed_zero")
    elif is_pure_status and is_gnss:
        kind, category, zero_motion = "gnss_query", "WGS84 经纬度查询", True
    elif is_error and motion_status == "confirmed_zero":
        kind, category, zero_motion = "boundary", "安全边界拦截", True
    elif is_error and motion_status != "confirmed_zero":
        kind = "recovery_required" if (state == "RECOVERY_REQUIRED" or motion_status == "unknown") else "motion_fault"
        category = "运动待核查 · 禁止盲目重发" if motion_status == "unknown" else "运动执行受阻"
        zero_motion = False
    elif is_pure_preview:
        kind, category, zero_motion = "route_preview", "只读路线试算", True
    elif is_pure_status:
        kind, category, zero_motion = "status_query", "实时状态查询", True
    elif is_compound:
        kind, category, zero_motion = "compound", "多步复合任务", False
    elif nav_step:
        kind = "navigation"
        category = "批量设施巡检" if any(k in query_text for k in ("所有", "全部", "逐个", "巡检")) else "语义导航"
    elif inspect_step:
        kind, category = "inspect", "局部坐标巡检"
    elif steps:
        kind, category, zero_motion = "custom_tool", TOOL_LABELS.get(tools[-1], tools[-1] or "工具查询"), not has_motion_tool

    blocks: list[dict[str, Any]] = [stepper_block]
    actions: list[dict[str, Any]] = []
    map_overlay: dict[str, Any] | None = None
    headline = _clip(detail, 320)

    # Archetype A: WGS84 GNSS query
    if kind == "gnss_query" and isinstance(last_status.get("evidence"), dict):
        ev = last_status["evidence"]
        lat, lon = ev.get("latitude"), ev.get("longitude")
        lat_s = f"{abs(float(lat)):.7f}° {'N' if float(lat) >= 0 else 'S'}" if _fin(lat) else "—"
        lon_s = f"{abs(float(lon)):.7f}° {'E' if float(lon) >= 0 else 'W'}" if _fin(lon) else "—"
        q = ev.get("fix_quality")
        if isinstance(q, int) and not isinstance(q, bool) and q in RTK_QUALITY_LABELS:
            q_label = RTK_QUALITY_LABELS[q]
        elif ev.get("fix_status"):
            q_label = str(ev["fix_status"])
        elif q is not None:
            q_label = f"Q={q}"
        else:
            q_label = "未知"
        q_tone = "ok" if (q == 4 or "FIXED" in str(ev.get("fix_status") or "").upper()) else ("info" if (q == 5 or "FLOAT" in str(ev.get("fix_status") or "").upper()) else "warn")
        age_s = f"{float(ev['age_s']):.2f} s" if _fin(ev.get("age_s")) else "—"
        blocks.append({
            "type": "metrics",
            "columns": 4,
            "items": [
                {"label": "纬度 · Latitude", "value": lat_s, "mono": True, "emphasis": True},
                {"label": "经度 · Longitude", "value": lon_s, "mono": True, "emphasis": True},
                {"label": "GNSS / RTK 解算质量", "value": q_label, "tone": q_tone},
                {"label": "观测源与鲜度", "value": f"{ev.get('source') or '/rtk/gngga'} · {age_s}", "mono": True},
            ],
        })
        if _fin(lat) and _fin(lon):
            headline = f"已获取实时 WGS84 坐标 {lat_s}，{lon_s}"
            actions.append({
                "id": "copy-gnss",
                "kind": "copy",
                "label": "复制经纬度",
                "style": "primary",
                "requires_write": False,
                "text": f"{float(lat):.7f}, {float(lon):.7f}",
            })
        elif not headline:
            headline = "当前无有效 WGS84 经纬度读数"
        actions.append({"id": "open-rtk", "kind": "open_sensor", "label": "打开 GPS-RTK 浮窗", "style": "secondary", "requires_write": False, "sensor": "rtk"})

    # Archetype B: Odometry / Speed / Stopped status query (never splice velocity across different timestamps!)
    elif kind == "status_query" and isinstance(last_status.get("evidence"), dict):
        ev = last_status["evidence"]
        src = ev
        x = float(src["x"]) if _fin(src.get("x")) else None
        y = float(src["y"]) if _fin(src.get("y")) else None
        yaw = float(src["yaw"]) if _fin(src.get("yaw")) else None
        v = float(src["speed"]) if _fin(src.get("speed")) else (float(src["v"]) if _fin(src.get("v")) else None)
        w = float(src["yaw_rate"]) if _fin(src.get("yaw_rate")) else (float(src["w"]) if _fin(src.get("w")) else None)
        frame = str(src.get("frame") or "坐标系未上报")
        heading_deg = round(math.degrees(yaw), 1) if yaw is not None else None
        if v is not None and w is not None:
            near_zero = abs(v) <= 0.02 and abs(w) <= 0.05
            motion_val = "单帧静止读数（仅本次采样）" if near_zero else "底盘行驶中（单帧采样）"
            motion_tone = "ok" if near_zero else "info"
            headline = "单帧采样速度近零（只读查询）" if near_zero else "底盘正在移动（只读采样）"
        elif v is not None:
            if abs(v) > 0.02:
                motion_val, motion_tone = "底盘行驶中（单帧线速非零）", "info"
                headline = "底盘正在移动（仅单帧线速读数）"
            else:
                motion_val, motion_tone = "角速未上报（未判定停稳）", "warn"
                headline = "已读取单帧线速，缺少角速读数（未判定停稳）"
        elif w is not None:
            motion_val, motion_tone = ("本次采样底盘转动", "info") if abs(w) > 0.05 else ("线速未上报（未判定停稳）", "warn")
            headline = "已读取单帧角速，缺少线速读数"
        else:
            motion_val, motion_tone = "等待速度读数", "warn"
            headline = "已读取实时位姿状态"
        vel_text = (
            f"{v:.3f} m/s · {w:.3f} rad/s"
            if (v is not None and w is not None)
            else (f"{v:.3f} m/s · 角速未上报" if v is not None else f"线速未上报 · {w:.3f} rad/s" if w is not None else "—")
        )
        heading_item: dict[str, Any] = {"label": "当前航向角", "value": f"{heading_deg:.1f}°" if heading_deg is not None else "—", "mono": True}
        if heading_deg is not None:
            heading_item["visual"] = {"kind": "compass", "deg": heading_deg}
        blocks.append({
            "type": "metrics",
            "columns": 4,
            "items": [
                {"label": f"当前位置 ({frame})", "value": f"({x:.2f}, {y:.2f}) m" if (x is not None and y is not None) else "—", "mono": True, "emphasis": True},
                heading_item,
                {"label": "采样线速 / 角速", "value": vel_text, "mono": True},
                {"label": "本次采样运动态", "value": motion_val, "tone": motion_tone},
            ],
        })
        actions.extend([
            {"id": "focus-robot", "kind": "switch_view", "label": "3D 视角聚焦车辆", "style": "primary", "requires_write": False, "mode": "chase"},
            {"id": "open-chassis", "kind": "open_sensor", "label": "查看底盘与轮速浮窗", "style": "secondary", "requires_write": False, "sensor": "chassis"},
        ])

    # Archetype C: Read-only route preview
    elif kind == "route_preview" and isinstance(preview_step, dict) and isinstance(preview_step.get("evidence"), dict):
        ev = preview_step["evidence"]
        dest = ev.get("destination") if isinstance(ev.get("destination"), dict) else {}
        dest_name = str(dest.get("name") or (preview_step.get("args") or {}).get("place") or "目标地点")
        dest_tag = " · ".join(p for p in (f"[{dest['ocr_text']}]" if dest.get("ocr_text") else "", str(dest.get("zone_label") or "")) if p)
        len_m = float(ev["planned_length_m"]) if _fin(ev.get("planned_length_m")) else None
        path = ev.get("planned_path") if isinstance(ev.get("planned_path"), list) else []
        frame = str((ev.get("map_ref") or {}).get("frame") or (ev.get("start_pose") or {}).get("frame") or "odom")
        eta_sub = (
            f"预计行驶 {float(ev['estimated_travel_time_s']):.1f} s"
            if _fin(ev.get("estimated_travel_time_s"))
            else ("缺核验速度，耗时未知" if ev.get("travel_time_reason") == "no_verified_route_speed" else "")
        )
        blocks.append({
            "type": "metrics",
            "columns": 4,
            "items": [
                {"label": "解析目标实体", "value": dest_name, "emphasis": True, "sub": dest_tag or str(dest.get("entity_id") or "")},
                {"label": "规划试算路程", "value": f"{len_m:.2f} m" if len_m is not None else "—", "mono": True, "emphasis": True, "sub": eta_sub},
                {"label": "路径点数与坐标系", "value": f"{len(path)} 点 · {frame}", "mono": True},
                {"label": "通行核验与安全态", "value": "可通行 · 零运动派发" if ev.get("route_state") in ("COMPLETE", "WAYPOINT") else str(ev.get("route_state") or "已试算 · 零运动派发"), "tone": "ok"},
            ],
        })
        map_overlay = _validate_map_overlay({
            "kind": "route_preview",
            "frame": frame,
            "map_ref": ev.get("map_ref"),
            "label": f"试算 · {dest_name}" + (f" · {len_m:.1f}m" if len_m is not None else ""),
            "destination_name": dest_name,
            "length_m": len_m,
            "points": path,
        })
        headline = f"到「{dest_name}」试算路径长 {len_m:.2f} m（未下发任何运动指令）" if len_m is not None else f"已完成「{dest_name}」只读路线试算"
        preview_ref = ev.get("map_ref") if isinstance(ev.get("map_ref"), dict) else {}
        preview_binding = _validate_entity_binding({
            "entity_id": dest.get("entity_id"),
            "label": dest_name,
            "map_id": preview_ref.get("id"),
            "map_revision": preview_ref.get("revision"),
        })
        dispatch_action: dict[str, Any] = {
            "id": "dispatch-preview",
            "kind": "prefill",
            "label": f"立即前往 {dest_name} →",
            "style": "primary",
            "requires_write": True,
            "prompt": f"前往{dest_name}",
        }
        if preview_binding is not None and dest.get("state") == "resolved":
            dispatch_action["entity_binding"] = preview_binding
        actions.extend([
            dispatch_action,
            {"id": "view-2d", "kind": "switch_view", "label": "2D 全图看试算路线", "style": "secondary", "requires_write": False, "mode": "2d"},
            {"id": "clear-preview", "kind": "clear_preview", "label": "清除试算路线", "style": "secondary", "requires_write": False},
        ])

    # Archetype D: Ambiguous disambiguation
    elif kind == "ambiguous":
        blocks.append({"type": "callout", "tone": "warn", "text": headline or "检测到多个同名候选，请选择明确目标。"})
        if candidates:
            chips = []
            for c in candidates:
                meta = " · ".join(p for p in (c["ocr_text"], c["zone_label"], f"{c['topo_distance_m']:.1f}m" if c["topo_distance_m"] is not None else "") if p)
                chip_obj: dict[str, Any] = {
                    "label": f"前往 {c['name']}",
                    "sub": meta,
                    "candidate": c["name"],
                    "entity_id": c["entity_id"],
                    "prefill": f"前往{c['name']}",
                    "requires_write": True,
                }
                if c.get("entity_binding"):
                    chip_obj["entity_binding"] = dict(c["entity_binding"])
                chips.append(chip_obj)
            blocks.append({"type": "choice_chips", "prompt": "请选择明确目标（点击预填确认）：", "items": chips})

    # Archetype E: Safety boundary / Uncompletable task refusal (ONLY when zero motion is proven!)
    elif kind == "boundary":
        diag = explain_uncompletable_reason(headline)
        category = diag["category"]
        headline = diag["text"]
        if len(stepper_block["items"]) == 1:
            stepper_block["items"] = [
                {"label": "意图与能力核验", "sub": "未通过 · 无法执行", "status": "warn"},
                {"label": "底盘安全护栏", "sub": "本任务零运动派发", "status": "ok"},
            ]
        blocks.append({"type": "callout", "tone": "warn", "title": "任务无法完成 · 本任务未派发运动", "text": diag["text"]})
        blocks.append({
            "type": "kv_list",
            "items": [
                {"key": "执行判定", "value": "无法完成（未派发运动）", "tone": "warn"},
                {"key": "拦截原因", "value": diag["reason_short"]},
                {"key": "建议处理 / 扩展路径", "value": diag["suggestion"]},
            ],
        })
        ready_chips = _derive_ready_chips(capabilities, published_places, snapshot)
        if ready_chips:
            blocks.append({
                "type": "choice_chips",
                "prompt": "当前站点已注册能力示例（来自能力目录与已发布地图）：",
                "items": ready_chips,
            })
        if retry_text:
            actions.append({"id": "edit-retry", "kind": "prefill", "label": "修改指令重试", "style": "primary", "requires_write": True, "prompt": retry_text})
        actions.append({"id": "new-task", "kind": "new_task", "label": "下发全新任务", "style": "secondary", "requires_write": True})

    # Archetype E2: Dispatched motion fault or unknown physical receipt (NEVER claim zero motion!)
    elif kind in ("recovery_required", "motion_fault"):
        motion_step = next(
            (s for s in reversed(history) if bool(s.get("physical_pin")) or str(s.get("tool") or "") in MOTION_TOOLS),
            None,
        )
        ev = motion_step.get("evidence") if isinstance(motion_step, dict) and isinstance(motion_step.get("evidence"), dict) else {}
        op_id = str((motion_step or {}).get("operation_id") or ev.get("motion_operation_id") or "")
        is_unknown = (kind == "recovery_required")
        callout_title = "运动结果待核查 · 切勿盲目重复派发" if is_unknown else "运动执行受阻 / 已中止（非零运动）"
        callout_text = headline or (
            "运动步骤的物理执行结果未知，请按原操作核对调度记录和控制器见证。"
            if is_unknown
            else "运动步骤已派发但在执行期间受阻中止，请核对控制器与原运动面板的实际位姿与停车证据。"
        )
        blocks.append({"type": "callout", "tone": "danger" if is_unknown else "warn", "title": callout_title, "text": callout_text})
        kv_items: list[dict[str, Any]] = [
            {
                "key": "运动派发事实",
                "value": "已派发运动，结果待核对" if is_unknown and motion_status == "dispatched" else "派发或结果待核对" if is_unknown else "已派发运动后中止",
                "tone": "danger" if is_unknown else "warn",
            },
            {"key": "账本状态", "value": state, "mono": True},
        ]
        if op_id:
            kv_items.append({"key": "原操作 ID", "value": op_id, "mono": True})
        if isinstance(ev.get("observed_xy"), (list, tuple)) and len(ev["observed_xy"]) >= 2 and _fin(ev["observed_xy"][0]) and _fin(ev["observed_xy"][1]):
            kv_items.append({"key": "最后观测位姿", "value": f"({float(ev['observed_xy'][0]):.2f}, {float(ev['observed_xy'][1]):.2f}) m", "mono": True})
        else:
            kv_items.append({"key": "停稳核验", "value": "以原运动面板与控制器为准", "tone": "warn"})
        blocks.append({"type": "kv_list", "items": kv_items})
        actions.append({"id": "open-review", "kind": "link", "label": "打开运行复盘核对原操作", "style": "primary", "requires_write": False, "href": f"#review?task={task_id}"})

    # Archetype F: Navigation / Inspect / Compound
    elif kind in ("navigation", "inspect", "compound"):
        primary = nav_step or inspect_step
        ev = primary.get("evidence") if isinstance(primary, dict) and isinstance(primary.get("evidence"), dict) else {}
        dest = ev.get("destination") if isinstance(ev.get("destination"), dict) else {}
        done_steps = sum(1 for s in history if str(s.get("status") or s.get("state") or "").upper() in ("SUCCEEDED", "VERIFIED"))
        metrics = []
        if dest.get("name") or (isinstance(primary, dict) and (primary.get("args") or {}).get("place")):
            metrics.append({
                "label": "当前目标",
                "value": str(dest.get("name") or (primary.get("args") or {}).get("place")),
                "emphasis": True,
                "sub": str(dest.get("zone_label") or dest.get("entity_id") or ""),
            })
        elif isinstance(inspect_step, dict) and isinstance((inspect_step.get("args") or {}).get("points"), list) and inspect_step["args"]["points"]:
            pt = inspect_step["args"]["points"][0]
            if isinstance(pt, (list, tuple)) and len(pt) >= 2 and _fin(pt[0]) and _fin(pt[1]):
                metrics.append({"label": "目标坐标", "value": f"({float(pt[0]):.2f}, {float(pt[1]):.2f}) m", "mono": True, "emphasis": True})
        if isinstance(ev.get("observed_xy"), (list, tuple)) and len(ev["observed_xy"]) >= 2 and _fin(ev["observed_xy"][0]) and _fin(ev["observed_xy"][1]):
            metrics.append({"label": "最后观测位置", "value": f"({float(ev['observed_xy'][0]):.2f}, {float(ev['observed_xy'][1]):.2f}) m", "mono": True, "tone": "ok"})
        metrics.append({
            "label": "步骤进度",
            "value": f"{done_steps} / {len(history)} 步",
            "mono": True,
            "tone": "ok" if state == "SUCCEEDED" else "info",
        })
        if isinstance(last_status, dict) and isinstance(last_status.get("evidence"), dict) and _fin(last_status["evidence"].get("x")) and _fin(last_status["evidence"].get("y")):
            sev = last_status["evidence"]
            metrics.append({"label": "汇报位姿", "value": f"({float(sev['x']):.2f}, {float(sev['y']):.2f}) m", "mono": True})
        blocks.append({"type": "metrics", "columns": min(4, max(2, len(metrics))), "items": metrics})
        if len(history) >= 2:
            blocks.append({
                "type": "gauge_list",
                "items": [{
                    "label": "任务步骤完成度",
                    "value_text": f"{done_steps} / {len(history)} 步",
                    "ratio": done_steps / len(history),
                    "tone": "ok" if done_steps == len(history) else "info",
                }],
            })

    # Archetype G: Arbitrary unknown future tool — automatic evidence introspection!
    elif steps:
        last_ev = steps[-1].get("evidence")
        blocks.extend(introspect_evidence_blocks(last_ev, title=category))

    if can_pause and kind not in ("boundary", "ambiguous") and not (zero_motion and is_error):
        actions.append({"id": "pause", "kind": "pause", "label": "暂停任务", "style": "secondary", "requires_write": True, "task_id": task_id})
    if can_resume:
        actions.append({"id": "resume", "kind": "resume", "label": "恢复任务", "style": "primary", "requires_write": True, "task_id": task_id})

    result: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "task_id": task_id,
        "state": state,
        "kind": kind,
        "tone": tone,
        "category": category,
        "engine_badge": engine_badge,
        "zero_motion": zero_motion,
        "title": title,
        "headline": headline,
        "blocks": blocks[:MAX_BLOCKS],
        "actions": actions[:MAX_ACTIONS],
    }
    if map_overlay is not None:
        result["map_overlay"] = map_overlay
    return result
