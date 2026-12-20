"""Universal Human-in-the-Loop (HIL) interaction contract and domain adapters.

Pure Python stdlib only (no ROS, no plugin/agent/console imports).
Implements SDD-072 so autonomous calibration, mission agents, exploration planners,
and any future tool or ROS node share one structured operator attention contract.
"""
from __future__ import annotations

import math
import re
import time
import uuid

SCHEMA_VERSION = 1

INTERACTION_KINDS = (
    "physical_action",
    "confirm",
    "choice",
    "text_answer",
    "form_input",
)

URGENCY_LEVELS = (
    "safety",
    "blocking",
    "action_needed",
    "info",
)

URGENCY_RANK = {level: idx for idx, level in enumerate(URGENCY_LEVELS)}

ALLOWED_ROUTES = (
    "interaction_hub",
    "calibration_zone_clear",
    "calibration_resume",
    "calibration_board_form",
    "exploration_intervene",
    "agent_retry",
    "agent_pause",
    "agent_followup",
)

VISUAL_HINTS = (
    "tilt_pitch_toward",
    "tilt_pitch_away",
    "tilt_yaw_left",
    "tilt_yaw_right",
    "tilt_roll_left",
    "tilt_roll_right",
    "board_common",
    "board_bottom",
    "zone_clear",
    "board_geometry",
    "choice_branch",
    "question",
    "safety_check",
    "none",
)

OPTION_STYLES = ("primary", "secondary", "danger")

ROS_REQUEST_TOPIC = "/edge/human_interaction/request"
ROS_RESPONSE_TOPIC = "/edge/human_interaction/response"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_OP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_DEFICIT_SPECS = {
    "pitch_toward_robot": {
        "title": "请将标定板上边缘向车头方向倾斜",
        "visual_hint": "tilt_pitch_toward",
        "step_action": "双手扶住标定板两侧，将板上边缘朝车头方向前倾",
        "voice_action": "请将标定板上边缘向车头方向倾斜",
    },
    "pitch_down": {
        "title": "请将标定板上边缘向车头方向倾斜",
        "visual_hint": "tilt_pitch_toward",
        "step_action": "双手扶住标定板两侧，将板上边缘朝车头方向前倾",
        "voice_action": "请将标定板上边缘向车头方向倾斜",
    },
    "pitch_away_from_robot": {
        "title": "请将标定板上边缘向远离车头方向后仰",
        "visual_hint": "tilt_pitch_away",
        "step_action": "双手扶住标定板两侧，将板上边缘朝远离车头方向后仰",
        "voice_action": "请将标定板上边缘向远离车头方向后仰",
    },
    "pitch_up": {
        "title": "请将标定板上边缘向远离车头方向后仰",
        "visual_hint": "tilt_pitch_away",
        "step_action": "双手扶住标定板两侧，将板上边缘朝远离车头方向后仰",
        "voice_action": "请将标定板上边缘向远离车头方向后仰",
    },
    "yaw_left_toward_robot": {
        "title": "请将标定板左侧边缘向车头方向偏转",
        "visual_hint": "tilt_yaw_left",
        "step_action": "站在板侧，将标定板左侧边缘朝车头方向轻轻偏转",
        "voice_action": "请将标定板左侧边缘向车头方向偏转",
    },
    "yaw_right_toward_robot": {
        "title": "请将标定板右侧边缘向车头方向偏转",
        "visual_hint": "tilt_yaw_right",
        "step_action": "站在板侧，将标定板右侧边缘朝车头方向轻轻偏转",
        "voice_action": "请将标定板右侧边缘向车头方向偏转",
    },
    "roll_left": {
        "title": "请将标定板左上角向下压低倾斜",
        "visual_hint": "tilt_roll_left",
        "step_action": "从车头看向标定板方向，将板左上角向下压低倾斜",
        "voice_action": "请将标定板左上角向下压低倾斜",
    },
    "roll_right": {
        "title": "请将标定板右上角向下压低倾斜",
        "visual_hint": "tilt_roll_right",
        "step_action": "从车头看向标定板方向，将板右上角向下压低倾斜",
        "voice_action": "请将标定板右上角向下压低倾斜",
    },
    "bottom": {
        "title": "请将标定板后仰并适度放低至画面底部",
        "visual_hint": "board_bottom",
        "step_action": "将板上边缘向远离车头方向后仰，并适度降低板高让下排角码进入画面底部",
        "voice_action": "请将标定板后仰并适度放低，让下排角码进入画面底部",
    },
    "common": {
        "title": "请将标定板正对车头放入相机与前雷达共同视野",
        "visual_hint": "board_common",
        "step_action": "将标定板正对车头平举，确保整块板与四个圆孔后方留空且完整入镜",
        "voice_action": "请将标定板正对车头放入共同视野并保持静止",
    },
    "spread": {
        "title": "请将标定板侧边缘向车头方向斜向偏转",
        "visual_hint": "tilt_yaw_left",
        "step_action": "站在板侧，将标定板一侧边缘朝车头方向斜向偏转一个新角度",
        "voice_action": "请将标定板向车头方向斜向偏转一个新角度",
    },
    "holdout": {
        "title": "请换一个未采集过的板面倾角用于独立验证",
        "visual_hint": "tilt_pitch_toward",
        "step_action": "将标定板上边缘或侧边缘调整为一个与此前不同的新倾角",
        "voice_action": "请换一个未采集过的板面倾角并保持静止",
    },
}


class InteractionValidationError(ValueError):
    """Raised when a HIL request or response violates the SDD-072 contract."""

    def __init__(self, message: str, code: str = "interaction.invalid_request"):
        super().__init__(message)
        self.code = code


def _clean_text(value, max_len: int, *, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise InteractionValidationError("text field must be a string")
    text = _CONTROL_RE.sub(" ", value).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def _clean_id(value, field_name: str, *, required: bool = False, allow_slash: bool = False) -> str | None:
    if value is None or value == "":
        if required:
            raise InteractionValidationError(f"{field_name} is required")
        return None
    if not isinstance(value, str):
        raise InteractionValidationError(f"{field_name} must match identifier format")
    cleaned = value.strip()
    pattern = _OP_ID_RE if allow_slash else _ID_RE
    if not pattern.fullmatch(cleaned) or ".." in cleaned:
        raise InteractionValidationError(f"{field_name} must match identifier format")
    return cleaned


def _clean_scalar(value):
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _clean_text(value, 160)
    if isinstance(value, (list, tuple)):
        return [_clean_scalar(v) for v in list(value)[:8]]
    return None


def _clean_shallow_dict(raw, *, max_keys: int = 16) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InteractionValidationError("metadata/payload must be a JSON object")
    out = {}
    for idx, (k, v) in enumerate(raw.items()):
        if idx >= max_keys:
            break
        if not isinstance(k, str) or not k or len(k) > 64:
            continue
        cleaned = _clean_scalar(v)
        if cleaned is not None:
            out[k] = cleaned
    return out


def _default_visual_hint(kind: str) -> str:
    return {
        "choice": "choice_branch",
        "text_answer": "question",
        "confirm": "safety_check",
        "form_input": "board_geometry",
        "physical_action": "none",
    }.get(kind, "none")


def normalize_interaction_request(
    raw: dict,
    *,
    now_s: float | None = None,
    allow_generated_id: bool = False,
) -> dict:
    """Validate and normalize a HumanInteractionRequest (schema_version=1)."""
    if not isinstance(raw, dict):
        raise InteractionValidationError("interaction request must be a JSON object")
    version = raw.get("schema_version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION or type(version) is not int:
        raise InteractionValidationError(
            f"unsupported schema_version: {version!r}",
            code="interaction.unsupported_schema",
        )

    now = float(time.time() if now_s is None else now_s)
    req_id = raw.get("request_id")
    if (req_id is None or req_id == "") and allow_generated_id:
        req_id = "hil-" + uuid.uuid4().hex[:12]
    request_id = _clean_id(req_id, "request_id", required=True)

    kind = raw.get("kind", "choice")
    if kind not in INTERACTION_KINDS:
        raise InteractionValidationError(f"unsupported kind: {kind!r}")

    urgency = raw.get("urgency", "action_needed")
    if urgency not in URGENCY_LEVELS:
        raise InteractionValidationError(f"unsupported urgency: {urgency!r}")

    route = raw.get("route", "interaction_hub")
    if route not in ALLOWED_ROUTES:
        raise InteractionValidationError(f"unsupported route: {route!r}")

    title = _clean_text(raw.get("title"), 120)
    if not title:
        raise InteractionValidationError("title is required")

    summary = _clean_text(raw.get("summary"), 400)
    why = _clean_text(raw.get("why"), 400)
    source = _clean_text(raw.get("source"), 64, default="agent") or "agent"
    source_label = _clean_text(raw.get("source_label"), 48, default=source) or source
    robot_state_badge = _clean_text(raw.get("robot_state_badge"), 64)
    hold_condition = _clean_text(raw.get("hold_condition"), 240)
    voice_cue = _clean_text(raw.get("voice_cue"), 240) or title
    text_placeholder = _clean_text(
        raw.get("text_placeholder"),
        160,
        default="输入你的回答、判断或处理方案…",
    )

    visual_hint = raw.get("visual_hint")
    if visual_hint is None or visual_hint == "":
        visual_hint = _default_visual_hint(kind)
    elif visual_hint not in VISUAL_HINTS:
        raise InteractionValidationError(f"unsupported visual_hint: {visual_hint!r}")

    raw_steps = raw.get("steps")
    steps: list[str] = []
    if raw_steps is not None:
        if not isinstance(raw_steps, list):
            raise InteractionValidationError("steps must be a list of strings")
        for item in raw_steps[:8]:
            step_text = _clean_text(item, 220)
            if step_text:
                steps.append(step_text)

    raw_options = raw.get("options")
    options: list[dict] = []
    seen_option_ids: set[str] = set()
    if raw_options is not None:
        if not isinstance(raw_options, list):
            raise InteractionValidationError("options must be a list")
        for entry in raw_options[:8]:
            if not isinstance(entry, dict):
                raise InteractionValidationError("each option must be an object")
            opt_id = _clean_id(entry.get("id"), "option.id", required=True)
            if opt_id in seen_option_ids:
                raise InteractionValidationError(f"duplicate option id: {opt_id}")
            seen_option_ids.add(opt_id)
            opt_label = _clean_text(entry.get("label"), 80)
            if not opt_label:
                raise InteractionValidationError(f"option {opt_id} requires label")
            opt_style = entry.get("style", "secondary")
            if opt_style not in OPTION_STYLES:
                raise InteractionValidationError(f"invalid option style: {opt_style!r}")
            opt_route = entry.get("route")
            if opt_route is not None and opt_route not in ALLOWED_ROUTES:
                raise InteractionValidationError(f"invalid option route: {opt_route!r}")
            options.append(
                {
                    "id": opt_id,
                    "label": opt_label,
                    "description": _clean_text(entry.get("description"), 180),
                    "style": opt_style,
                    "route": opt_route,
                    "payload": _clean_shallow_dict(entry.get("payload")),
                }
            )

    allow_free_text = raw.get("allow_free_text")
    if allow_free_text is None:
        allow_free_text = kind == "text_answer"
    elif not isinstance(allow_free_text, bool):
        raise InteractionValidationError("allow_free_text must be a boolean")

    actionable = raw.get("actionable", True)
    if not isinstance(actionable, bool):
        raise InteractionValidationError("actionable must be a boolean")

    created_at = raw.get("created_at")
    if created_at is None:
        created_at = now
    elif type(created_at) not in (int, float) or not math.isfinite(created_at) or created_at <= 0:
        raise InteractionValidationError("created_at must be a finite positive timestamp")
    else:
        created_at = float(created_at)

    expires_at = raw.get("expires_at")
    if expires_at is not None:
        if type(expires_at) not in (int, float) or not math.isfinite(expires_at) or expires_at <= 0:
            raise InteractionValidationError("expires_at must be a finite positive timestamp")
        expires_at = float(expires_at)
    elif raw.get("ttl_s") is not None:
        ttl = raw.get("ttl_s")
        if type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl <= 0 or ttl > 86400:
            raise InteractionValidationError("ttl_s must be between 0 and 86400 seconds")
        expires_at = created_at + float(ttl)

    raw_context = raw.get("context") or {}
    if not isinstance(raw_context, dict):
        raise InteractionValidationError("context must be an object")
    context = {}
    for key in ("task_id", "operation_id", "trace_id", "parent_event_id", "mission_id", "step_id", "anomaly_id"):
        val = raw_context.get(key) if key in raw_context else raw.get(key)
        cleaned_val = _clean_id(val, f"context.{key}", required=False, allow_slash=(key == "operation_id"))
        if cleaned_val is not None:
            context[key] = cleaned_val

    visual_meta = _clean_shallow_dict(raw.get("visual_meta"))

    return {
        "schema_version": SCHEMA_VERSION,
        "request_id": request_id,
        "source": source,
        "source_label": source_label,
        "route": route,
        "kind": kind,
        "urgency": urgency,
        "title": title,
        "summary": summary,
        "why": why,
        "robot_state_badge": robot_state_badge,
        "hold_condition": hold_condition,
        "visual_hint": visual_hint,
        "visual_meta": visual_meta,
        "voice_cue": voice_cue,
        "steps": steps,
        "options": options,
        "allow_free_text": allow_free_text,
        "text_placeholder": text_placeholder,
        "actionable": actionable,
        "context": context,
        "created_at": created_at,
        "expires_at": expires_at,
    }


def normalize_interaction_response(
    raw: dict,
    *,
    request: dict | None = None,
    now_s: float | None = None,
) -> dict:
    """Validate and normalize an operator HumanInteractionResponse."""
    if not isinstance(raw, dict):
        raise InteractionValidationError(
            "interaction response must be a JSON object",
            code="interaction.invalid_response",
        )
    request_id = _clean_id(raw.get("request_id"), "request_id", required=True)
    option_id = _clean_id(raw.get("option_id"), "option_id", required=False)
    text = _clean_text(raw.get("text"), 2048)
    actor = _clean_text(raw.get("actor"), 64, default="operator") or "operator"
    confirmed = raw.get("confirmed")
    if confirmed is not None and not isinstance(confirmed, bool):
        raise InteractionValidationError(
            "confirmed must be a boolean",
            code="interaction.invalid_response",
        )
    payload = _clean_shallow_dict(raw.get("payload"))

    route = raw.get("route")
    if route is not None and route not in ALLOWED_ROUTES:
        raise InteractionValidationError(
            f"unsupported route: {route!r}",
            code="interaction.invalid_response",
        )

    matched_option = None
    if request is not None:
        if request.get("request_id") != request_id:
            raise InteractionValidationError(
                "request_id mismatch",
                code="interaction.request_mismatch",
            )
        options = request.get("options") or []
        if option_id is not None and options:
            matched_option = next((opt for opt in options if opt["id"] == option_id), None)
            if matched_option is None:
                raise InteractionValidationError(
                    f"unknown option_id: {option_id}",
                    code="interaction.invalid_option",
                )
        if not option_id and text and not request.get("allow_free_text"):
            raise InteractionValidationError(
                "free-text response is not enabled for this request",
                code="interaction.text_not_allowed",
            )
        if route is None:
            route = (matched_option or {}).get("route") or request.get("route") or "interaction_hub"

    if not option_id and not text and confirmed is not True and not payload:
        raise InteractionValidationError(
            "provide option_id, text, confirmed=true, or payload",
            code="interaction.empty_response",
        )

    now = float(time.time() if now_s is None else now_s)
    context = {}
    raw_ctx = raw.get("context") if isinstance(raw.get("context"), dict) else {}
    req_ctx = (request.get("context") or {}) if isinstance(request, dict) else {}
    for key in ("task_id", "operation_id", "trace_id", "parent_event_id", "mission_id", "step_id", "anomaly_id"):
        val = raw_ctx.get(key) or raw.get(key) or req_ctx.get(key)
        cleaned_val = _clean_id(val, f"context.{key}", required=False, allow_slash=(key == "operation_id"))
        if cleaned_val is not None:
            context[key] = cleaned_val

    return {
        "schema_version": SCHEMA_VERSION,
        "request_id": request_id,
        "route": route or "interaction_hub",
        "option_id": option_id,
        "option_label": (matched_option or {}).get("label", ""),
        "text": text,
        "confirmed": confirmed if confirmed is not None else bool(option_id or text),
        "payload": {**((matched_option or {}).get("payload") or {}), **payload},
        "actor": actor,
        "context": context,
        "responded_at": now,
    }


def sort_interactions(items: list[dict]) -> list[dict]:
    """Sort requests deterministically: safety > blocking > action_needed > info, oldest first."""
    return sorted(
        items,
        key=lambda item: (
            URGENCY_RANK.get(item.get("urgency", "info"), 99),
            float(item.get("created_at") or 0.0),
            str(item.get("request_id") or ""),
        ),
    )


def interaction_summary(pending: list[dict], recent_resolved: list[dict] | None = None) -> dict:
    """Build compact summary for /api/state without inflating idle payload size."""
    ordered = sort_interactions(list(pending or []))
    top = ordered[0] if ordered else None
    counts = {level: 0 for level in URGENCY_LEVELS}
    for item in ordered:
        lvl = item.get("urgency")
        if lvl in counts:
            counts[lvl] += 1
    return {
        "pending_count": len(ordered),
        "highest_urgency": top["urgency"] if top else None,
        "top_id": top["request_id"] if top else None,
        "top_title": top["title"] if top else None,
        "resolved_count": len(recent_resolved or []),
        "counts": counts,
    }


def interaction_from_calibration(status: dict | None, *, now_s: float | None = None) -> dict | None:
    """Project calibration workstation status into a universal HIL request when operator action is needed."""
    if not isinstance(status, dict):
        return None
    if status.get("user_paused") is True:
        return None
    state = status.get("state")
    phase = status.get("phase")
    method = status.get("method") if isinstance(status.get("method"), dict) else {}
    feedback = status.get("capture_feedback") if isinstance(status.get("capture_feedback"), dict) else {}
    board = status.get("board_geometry") if isinstance(status.get("board_geometry"), dict) else {}
    task_id = status.get("task_id") if isinstance(status.get("task_id"), str) and status.get("task_id") else None
    op_id = status.get("active_operation") if isinstance(status.get("active_operation"), str) else None
    context = {}
    if task_id:
        context["task_id"] = task_id
    if op_id:
        context["operation_id"] = op_id

    four_holes = method.get("geometry_type") == "four_holes" or method.get("target") == "four_hole_board"
    paused = state == "PAUSED_FOR_OPERATOR" or phase == "PAUSED_FOR_OPERATOR"
    fb_cond = feedback.get("condition") or ""
    raw_deficit = feedback.get("board_deficit") if isinstance(feedback.get("board_deficit"), dict) else feedback.get("operator_deficit")
    has_board_assist_pause = isinstance(raw_deficit, dict) and bool(raw_deficit) or fb_cond in (
        "board_missing_in_lidar", "board_not_visible", "target_absent", "repeated_pose",
        "operator_angle_needed", "waiting_for_board_tilt", "front_four_holes_required",
        "front_markers_required", "place_board_front_and_grounded",
    )
    need_zone_clear = bool(
        (status.get("operator_zone_clear_required") or feedback.get("operator_zone_clear_required"))
        and (
            fb_cond == "operator_zone_clear_required"
            or (paused and not has_board_assist_pause)
        )
    )
    chassis_locked = bool(status.get("chassis_locked") or feedback.get("chassis_locked"))
    fault_kind = status.get("fault_kind") or feedback.get("fault_kind")

    # 1. Safety-critical: operator must step clear before chassis resumes relocation.
    if need_zone_clear:
        req_id = f"cal-zone-clear:{task_id or 'active'}"
        return normalize_interaction_request(
            {
                "request_id": req_id,
                "source": "calibration",
                "source_label": "自主标定",
                "route": "calibration_zone_clear",
                "kind": "confirm",
                "urgency": "safety",
                "title": "请退出车辆运动区域并确认安全",
                "summary": feedback.get("guidance") or status.get("message") or "标定需要机器人继续换位，请确认所有人员已退出车辆运动范围。",
                "why": "机器人将在确认清场后自动低速换位采集下一视角，必须先确保周围无人且通道畅通。",
                "robot_state_badge": "车辆已停稳 · 等待清场授权" if chassis_locked else "底盘待命 · 需安全清场",
                "hold_condition": "确认人员退至安全距离外后再点击授权按钮",
                "visual_hint": "zone_clear",
                "voice_cue": "请注意，车辆准备继续换位标定。请现场人员退出车辆运动区域，确认安全后点击确认。",
                "steps": [
                    "请现场所有人员退至小车四周至少 1.5 米以外的安全区域。",
                    "目视检查小车周围地面，确保无新增障碍物、线缆或工具遮挡。",
                    "确认安全后点击下方“我已退出车辆运动区域”按钮，机器人将自动继续换位采集。",
                ],
                "options": [
                    {
                        "id": "confirm_zone_clear",
                        "label": "我已退出车辆运动区域，允许继续换位",
                        "description": "向标定工位提交清场确认并自动续办原换位步骤",
                        "style": "primary",
                        "route": "calibration_zone_clear",
                    }
                ],
                "allow_free_text": False,
                "context": context,
            },
            now_s=now_s,
        )

    # 2. Safety fault: standstill not verified -> warn operator NOT to approach.
    if fault_kind == "standstill_unverified" and (paused or state in ("CALIBRATING", "RECOVERY_REQUIRED")):
        req_id = f"cal-safety:{task_id or 'active'}:standstill"
        return normalize_interaction_request(
            {
                "request_id": req_id,
                "source": "calibration",
                "source_label": "自主标定",
                "route": "calibration_resume",
                "kind": "confirm",
                "urgency": "safety",
                "title": "停车状态未证实 · 请暂勿靠近车辆",
                "summary": feedback.get("guidance") or status.get("message") or "未收到里程计停稳证据，已暂停人工近车配合。",
                "why": "在未证实底盘完全静止并锁止前，禁止人员进入车辆近旁举板。",
                "robot_state_badge": "停稳未证实 · 禁止靠近",
                "visual_hint": "safety_check",
                "voice_cue": "注意安全，停车状态尚未证实，请暂勿靠近车辆。",
                "steps": [
                    "保持在车辆运动范围外，不要伸手扶板或靠近底盘。",
                    "检查轮式里程计与底盘驱动在线状态，确认车辆物理静止。",
                    "故障解除后再复核并续办原标定任务。",
                ],
                "options": (
                    [
                        {
                            "id": "resume_calibration",
                            "label": "已确认底盘停稳，续办原步骤",
                            "style": "secondary",
                            "route": "calibration_resume",
                        }
                    ]
                    if paused and task_id
                    else []
                ),
                "actionable": bool(paused and task_id),
                "context": context,
            },
            now_s=now_s,
        )

    # 3. Unconfirmed four-hole board physical dimensions during active/paused calibration.
    board_unconfirmed = (
        four_holes
        and bool(board.get("profile_sha256"))
        and board.get("confirmed") is not True
        and (paused or state == "CALIBRATING" or feedback.get("condition") == "board_geometry_required")
    )
    if board_unconfirmed:
        req_id = f"cal-board-geometry:{board.get('profile_sha256', '')[:12] or 'active'}"
        return normalize_interaction_request(
            {
                "request_id": req_id,
                "source": "calibration",
                "source_label": "自主标定",
                "route": "calibration_board_form",
                "kind": "form_input",
                "urgency": "blocking",
                "title": "先核对并登记标定板实测尺寸",
                "summary": "采集样本前必须登记这块四孔标定板的方码边长、圆孔直径与中心距，防止几何误差污染外参求解。",
                "why": "外参求解器直接使用方码与圆孔物理间距作为尺度真值。",
                "robot_state_badge": "车辆已停稳 · 等待尺寸登记" if chassis_locked else "采集暂停 · 等待登记尺寸",
                "visual_hint": "board_geometry",
                "voice_cue": "请先在界面核对并保存这块标定板的实测尺寸，然后再开始采集。",
                "steps": [
                    "核对标定板编号，用直尺实测或核对加工图中的毫米尺寸。",
                    "在“实测标定板尺寸”面板点击“填入参考规格”（若有）并逐项复查。",
                    "勾选核实确认框，点击“保存已核实尺寸”后即可继续标定。",
                ],
                "options": [
                    {
                        "id": "open_board_form",
                        "label": "定位并展开标定板尺寸表单",
                        "description": "自动滚屏并展开页面内的尺寸登记表单",
                        "style": "primary",
                        "route": "calibration_board_form",
                    }
                ],
                "context": context,
            },
            now_s=now_s,
        )

    # 4. Operator board positioning / tilt / holdout assist (paused OR live waiting for front board / tilt).
    deficit = raw_deficit if isinstance(raw_deficit, dict) else {}
    deficit_code = deficit.get("code") or feedback.get("aim") or ""
    front_board_wait = (
        phase == "WAITING_FOR_FRONT_BOARD"
        or feedback.get("condition") in ("front_four_holes_required", "front_markers_required", "place_board_front_and_grounded")
    )
    needs_live_board_assist = (
        state == "CALIBRATING"
        and (
            phase in ("WAITING_FOR_TILT", "ADJUST_BOARD", "WAITING_FOR_FRONT_BOARD")
            or front_board_wait
            or bool(deficit_code)
            or feedback.get("condition") == "operator_angle_needed"
        )
    )
    if paused or needs_live_board_assist:
        if front_board_wait and not deficit_code:
            cond = feedback.get("condition") or ""
            spec = {
                "title": "请调整标定板位置，使前雷达看全四个圆孔" if cond == "front_four_holes_required" else "请将四孔标定板竖直放入车头共同视野",
                "visual_hint": "board_common",
                "step_action": (
                    "将标定板沿车头正前方拉远至约 2.7–3.0 m（确保上排两孔完整进入前雷达视场且四孔后方留空）"
                    if cond == "front_four_holes_required"
                    else "将标定板竖直放在车头正前方约 2.5–3.0 m 处，板底落地、四个角码正对相机"
                ),
                "voice_action": (
                    "相机已看到角码，但前雷达未看全四孔，请将标定板沿车头正前方移远至约二点八米，然后退到车侧"
                    if cond == "front_four_holes_required"
                    else "请将四孔标定板竖直放在车头正前方共同视野内，然后退到车侧"
                ),
            }
        else:
            has_samples = isinstance(status.get("samples"), int) and status.get("samples") > 0
            spec = _DEFICIT_SPECS.get(deficit_code) or (
                _DEFICIT_SPECS["common"]
                if (not has_samples and feedback.get("condition") in ("board_not_visible", "target_absent", "board_missing_in_lidar"))
                else {
                    "title": "请按现场指引调整标定板姿态",
                    "visual_hint": "board_common",
                    "step_action": "站在板侧按当前取景提示调整标定板位置与角度",
                    "voice_action": "请按屏幕提示调整标定板姿态并保持静止",
                }
            )
        deg = deficit.get("target_tilt_deg")
        deg_text = f"约 {int(round(deg))}°" if isinstance(deg, (int, float)) and math.isfinite(deg) else ""
        title = f"{spec['title']}{deg_text}" if deg_text and deg_text not in spec["title"] else spec["title"]
        step_action = f"{spec['step_action']}{deg_text}" if deg_text else spec["step_action"]
        accepted = status.get("samples") if isinstance(status.get("samples"), int) else deficit.get("accepted_poses")
        required = deficit.get("required_poses")
        if required is None and isinstance(method.get("min_fit"), int) and isinstance(method.get("min_holdout"), int):
            required = method["min_fit"] + method["min_holdout"]
        progress_note = f"（当前已保存 {accepted} / 至少 {required} 组有效板姿）" if isinstance(accepted, int) and isinstance(required, int) else ""

        visual_meta = {}
        if isinstance(deg, (int, float)) and math.isfinite(deg):
            visual_meta["target_tilt_deg"] = round(float(deg), 1)
        if isinstance(deficit.get("current_tilt_deg"), list):
            visual_meta["current_tilt_deg"] = deficit["current_tilt_deg"][:2]
        if isinstance(accepted, int):
            visual_meta["accepted_poses"] = accepted
        if isinstance(required, int):
            visual_meta["required_poses"] = required
        if isinstance(deficit.get("reference_direction"), str):
            visual_meta["reference_direction"] = deficit["reference_direction"]
        if deficit_code:
            visual_meta["deficit_code"] = deficit_code

        hold_cond = (
            deficit.get("hold_condition")
            or "四个角码与四个圆孔同时可见，保持静止直至系统提示本组采集完成"
        )
        summary = (
            deficit.get("instruction")
            or feedback.get("guidance")
            or status.get("message")
            or f"{step_action}，{hold_cond}。"
        )
        steps = [
            f"确认车辆已停稳并锁止后，站在标定板侧面（勿挡住相机与激光视野）。",
            f"{step_action}，确保四个角码完整入镜且四个圆孔后方留空。",
            (
                "板姿摆稳后点击下方“板已就位，续办原步骤”，随后保持静止直至采样完成。"
                if paused
                else "保持标定板静止不动，系统将自动完成本组稳态采集并播报下一步。"
            ),
        ]
        options = (
            [
                {
                    "id": "resume_calibration",
                    "label": "板已按图示就位，续办原步骤",
                    "description": "保留全部已保存样本，继续采集当前缺口视角",
                    "style": "primary",
                    "route": "calibration_resume",
                }
            ]
            if paused and task_id
            else []
        )
        req_id = f"cal-assist:{task_id or 'active'}:{deficit_code or phase or 'pause'}"
        return normalize_interaction_request(
            {
                "request_id": req_id,
                "source": "calibration",
                "source_label": "自主标定",
                "route": "calibration_resume",
                "kind": "physical_action",
                "urgency": "blocking" if paused else "action_needed",
                "title": title,
                "summary": summary,
                "why": f"当前机器人自主可达视角已不足以补齐板面法向激励{progress_note}，需要人工协助微调一次板姿。",
                "robot_state_badge": "车辆已停稳并锁止" if chassis_locked else "标定暂停等待配合",
                "hold_condition": hold_cond,
                "visual_hint": spec["visual_hint"],
                "visual_meta": visual_meta,
                "voice_cue": f"车辆已停稳并锁止。{spec['voice_action']}{deg_text}，保持四个角码和四孔可见。",
                "steps": steps,
                "options": options,
                "actionable": bool(options),
                "context": context,
            },
            now_s=now_s,
        )

    # 5. Calibration recovery required.
    if state == "RECOVERY_REQUIRED":
        req_id = f"cal-recovery:{task_id or 'active'}"
        return normalize_interaction_request(
            {
                "request_id": req_id,
                "source": "calibration",
                "source_label": "自主标定",
                "route": "calibration_resume",
                "kind": "confirm",
                "urgency": "blocking",
                "title": "本次标定需要现场复核后决定是否续办",
                "summary": status.get("message") or feedback.get("guidance") or "标定流程遇到异常并已安全停机，请检查传感器与现场条件。",
                "why": "在验证未通过或出现设备异常时，系统不会静默覆盖原有外参，需人工复核确认。",
                "robot_state_badge": "已停机保护 · 等待复核",
                "visual_hint": "safety_check",
                "voice_cue": "标定流程已安全暂停，请查看界面原因并复核现场环境。",
                "steps": [
                    "阅读上方异常说明，检查相机/雷达画面、光照反光或障碍物净空。",
                    "如需继续使用已保存样本，排除问题后点击“续办原步骤”。",
                ],
                "options": (
                    [
                        {
                            "id": "resume_calibration",
                            "label": "现场已复核，续办原步骤",
                            "style": "primary",
                            "route": "calibration_resume",
                        }
                    ]
                    if task_id
                    else []
                ),
                "actionable": bool(task_id),
                "context": context,
            },
            now_s=now_s,
        )

    return None


def interaction_from_agent_task(task: dict | None, *, now_s: float | None = None) -> dict | None:
    """Project an Agent task requiring human input, answer, or recovery into a HIL request."""
    if not isinstance(task, dict) or not isinstance(task.get("id"), str) or not task.get("id"):
        return None
    task_id = task["id"]
    state = task.get("state")
    steps = task.get("steps") if isinstance(task.get("steps"), list) else []
    trace_id = task.get("trace_id") if isinstance(task.get("trace_id"), str) else None

    # 1. Explicit structured human_request attached to the task or any pending/blocked step.
    explicit = task.get("human_request") or task.get("interaction_request")
    active_op = None
    if not isinstance(explicit, dict):
        for step in reversed(steps):
            if not isinstance(step, dict):
                continue
            cand = step.get("human_request") or step.get("interaction_request")
            if isinstance(cand, dict):
                explicit = cand
                active_op = step.get("operation_id")
                break
    if isinstance(explicit, dict) and state not in ("SUCCEEDED", "CANCELED", "PAUSED"):
        merged = dict(explicit)
        merged.setdefault("request_id", f"agent-ask:{task_id}")
        merged.setdefault("source", "agent")
        merged.setdefault("source_label", "Agent 任务")
        merged.setdefault("route", "agent_followup")
        ctx = dict(merged.get("context") or {})
        ctx.setdefault("task_id", task_id)
        if trace_id:
            ctx.setdefault("trace_id", trace_id)
        if active_op:
            ctx.setdefault("operation_id", active_op)
        merged["context"] = ctx
        return normalize_interaction_request(merged, now_s=now_s)

    # 2. Standard Agent BLOCKED / RECOVERY_REQUIRED state -> offer retry AND custom answer/plan.
    if state not in ("BLOCKED", "RECOVERY_REQUIRED"):
        return None

    blocked_step = None
    for step in reversed(steps):
        if isinstance(step, dict) and step.get("status") in ("blocked", "failed", "recovery_required", "verification_pending"):
            blocked_step = step
            break
    if blocked_step is None and steps and isinstance(steps[-1], dict):
        blocked_step = steps[-1]

    step_detail = ""
    if isinstance(blocked_step, dict):
        fb = blocked_step.get("feedback") if isinstance(blocked_step.get("feedback"), dict) else {}
        step_detail = fb.get("rationale") or blocked_step.get("detail") or ""
        active_op = blocked_step.get("operation_id")

    detail = step_detail or task.get("detail") or "当前任务步骤受阻，需要人工确认现场情况或给出下一步方案。"
    goal_text = task.get("text") or task_id
    options = []
    if task.get("can_retry"):
        options.append(
            {
                "id": "retry_task",
                "label": "现场已处理，续办原步骤",
                "description": "沿用原任务 ID 与已完成步骤继续执行",
                "style": "primary",
                "route": "agent_retry",
            }
        )

    context = {"task_id": task_id}
    if trace_id:
        context["trace_id"] = trace_id
    if active_op:
        context["operation_id"] = active_op

    return normalize_interaction_request(
        {
            "request_id": f"agent-task:{task_id}:{state.lower()}",
            "source": "agent",
            "source_label": "Agent 任务",
            "route": "agent_followup",
            "kind": "text_answer",
            "urgency": "blocking",
            "title": "Agent 任务受阻，等待你的处理或补充方案",
            "summary": detail,
            "why": f"原任务「{_clean_text(goal_text, 80)}」进入 {state} 状态，Agent 在获得你的确认或新方案前不会盲目重试。",
            "robot_state_badge": "任务已挂起 · 等待人类指示",
            "visual_hint": "question",
            "voice_cue": "任务执行遇到阻塞，请查看控制台说明，选择继续或输入你的处理方案。",
            "steps": [
                "核对上方受阻原因与现场实际环境。",
                "如果现场障碍已排除，可直接点击“现场已处理，续办原步骤”。",
                "如果需要改道、换策略或回答 Agent 的问题，请在下方输入框填写你的方案并提交。",
            ],
            "options": options,
            "allow_free_text": True,
            "text_placeholder": "输入你的回答、补充信息或替代方案（例如：绕过左侧箱子改去前门）…",
            "context": context,
        },
        now_s=now_s,
    )


def interaction_from_exploration(mission: dict | None, *, now_s: float | None = None) -> list[dict]:
    """Project unresolved exploration mission anomalies into choice HIL requests."""
    if not isinstance(mission, dict):
        return []
    task_id = mission.get("task_id") if isinstance(mission.get("task_id"), str) else None
    anomalies = mission.get("anomalies")
    if not isinstance(anomalies, list):
        single = mission.get("pending_anomaly") or mission.get("active_anomaly")
        anomalies = [single] if isinstance(single, dict) else []

    results = []
    for item in anomalies:
        if not isinstance(item, dict):
            continue
        if item.get("resolved") is True or item.get("status") in ("resolved", "skipped", "closed"):
            continue
        anomaly_id = item.get("anomaly_id") or item.get("id")
        if not isinstance(anomaly_id, str) or not _ID_RE.fullmatch(anomaly_id):
            continue
        a_task_id = item.get("task_id") or task_id
        if not isinstance(a_task_id, str) or not _ID_RE.fullmatch(a_task_id):
            continue
        title = _clean_text(item.get("title") or item.get("label"), 100) or "探索区域遇到异常，请选择处理策略"
        summary = _clean_text(item.get("detail") or item.get("reason") or item.get("message"), 360) or "请决定重试当前目标区域还是跳过并继续探索。"
        results.append(
            normalize_interaction_request(
                {
                    "request_id": f"explore:{a_task_id}:{anomaly_id}",
                    "source": "exploration",
                    "source_label": "自主探索",
                    "route": "exploration_intervene",
                    "kind": "choice",
                    "urgency": "blocking",
                    "title": title,
                    "summary": summary,
                    "why": "探索规划器检测到异常障碍或不可达区域，等待人工拍板策略。",
                    "robot_state_badge": "探索等待决策",
                    "visual_hint": "choice_branch",
                    "voice_cue": "自主探索遇到异常区域，请在界面选择重试或跳过。",
                    "steps": [
                        "结合地图查看异常所在区域的可通行情况。",
                        "选择“重试该区域”或“跳过并继续探索”以恢复任务。",
                    ],
                    "options": [
                        {
                            "id": "retry",
                            "label": "重试该区域",
                            "description": "重新尝试规划并进入当前异常区域",
                            "style": "primary",
                            "route": "exploration_intervene",
                            "payload": {"decision": "retry"},
                        },
                        {
                            "id": "skip",
                            "label": "跳过并继续探索",
                            "description": "标记该区域跳过，转往下一个前沿目标",
                            "style": "secondary",
                            "route": "exploration_intervene",
                            "payload": {"decision": "skip"},
                        },
                    ],
                    "context": {
                        "task_id": a_task_id,
                        "anomaly_id": anomaly_id,
                    },
                },
                now_s=now_s,
            )
        )
    return sort_interactions(results)
