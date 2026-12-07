"""Bounded, thread-safe Human-in-the-Loop interaction hub for the Edge Console.

Implements SDD-072:
- Receives universal HIL requests via HTTP (/api/interactions/request) or ROS 2
  (/edge/human_interaction/request).
- Records auditable human.interaction.* events in Console SQLite history.
- Publishes operator responses back to ROS 2 (/edge/human_interaction/response)
  and makes resolutions queryable via HTTP (GET /api/interactions?request_id=...).
"""
from __future__ import annotations

from collections import deque
import json
import threading
import time

from edge_contracts.human_interaction import (
    InteractionValidationError,
    ROS_REQUEST_TOPIC,
    ROS_RESPONSE_TOPIC,
    SCHEMA_VERSION,
    interaction_summary,
    normalize_interaction_request,
    normalize_interaction_response,
    sort_interactions,
)


MAX_ROS_PAYLOAD_BYTES = 16384


class InteractionNotFoundError(LookupError):
    code = "interaction.not_found"


class InteractionConflictError(RuntimeError):
    code = "interaction.already_resolved"


class InteractionHub:
    """Thread-safe in-memory queue + ROS 2 bridge + audit logger for HIL requests."""

    def __init__(
        self,
        observer=None,
        *,
        max_pending: int = 32,
        max_history: int = 64,
        ros_enabled: bool = True,
    ):
        self.observer = observer
        self.max_pending = max(1, int(max_pending))
        self.max_history = max(1, int(max_history))
        self._lock = threading.RLock()
        self._pending: dict[str, dict] = {}
        self._resolved: deque[dict] = deque(maxlen=self.max_history)
        self._resolved_by_id: dict[str, dict] = {}
        self._ros_string_cls = None
        self._ros_pub = None
        self._ros_sub = None
        self._last_invalid_warn_mono = float("-inf")

        if ros_enabled and observer is not None and hasattr(observer, "create_subscription"):
            try:
                from std_msgs.msg import String  # noqa: PLC0415

                self._ros_string_cls = String
                self._ros_sub = observer.create_subscription(
                    String,
                    ROS_REQUEST_TOPIC,
                    self._on_ros_request,
                    32,
                )
                self._ros_pub = observer.create_publisher(
                    String,
                    ROS_RESPONSE_TOPIC,
                    32,
                )
            except Exception:
                self._ros_string_cls = None
                self._ros_sub = None
                self._ros_pub = None

    def _audit(self, kind: str, source: str, detail: str, *, level: str = "info", context: dict | None = None, data: dict | None = None):
        obs = self.observer
        if obs is None or not hasattr(obs, "event"):
            return
        ctx = context or {}
        trace = {
            "module": "edge.console.hil",
            "layer": "console",
            "code": kind,
        }
        for key in ("task_id", "trace_id", "parent_event_id"):
            if ctx.get(key):
                trace[key] = ctx[key]
        try:
            obs.event(
                kind,
                source,
                detail,
                level=level,
                mission_id=ctx.get("task_id") or ctx.get("mission_id"),
                operation_id=ctx.get("operation_id"),
                data=data or {},
                trace=trace,
            )
        except Exception:
            pass

    def _publish_ros_response(self, response: dict):
        if self._ros_pub is None or self._ros_string_cls is None:
            return
        try:
            msg = self._ros_string_cls()
            msg.data = json.dumps(response, ensure_ascii=False, separators=(",", ":"))
            self._ros_pub.publish(msg)
        except Exception:
            pass

    def _store_resolved(self, record: dict):
        if len(self._resolved) >= self.max_history:
            evicted = self._resolved.pop()
            evicted_id = evicted.get("request_id")
            if evicted_id and self._resolved_by_id.get(evicted_id) is evicted:
                self._resolved_by_id.pop(evicted_id, None)
        self._resolved.appendleft(record)
        req_id = record.get("request_id")
        if req_id:
            self._resolved_by_id[req_id] = record

    def prune_expired(self, now_s: float | None = None) -> list[dict]:
        now = float(time.time() if now_s is None else now_s)
        expired_items = []
        with self._lock:
            expired_ids = [
                req_id
                for req_id, req in self._pending.items()
                if req.get("expires_at") is not None and float(req["expires_at"]) <= now
            ]
            for req_id in expired_ids:
                req = self._pending.pop(req_id)
                record = {
                    "schema_version": SCHEMA_VERSION,
                    "request_id": req_id,
                    "status": "expired",
                    "request": req,
                    "response": None,
                    "resolved_at": now,
                }
                self._store_resolved(record)
                expired_items.append(record)
        for record in expired_items:
            req = record["request"]
            self._audit(
                "human.interaction.expired",
                f"hil:{req['source']}",
                f"人机协同请求超时未回复：{req['title']}",
                level="warn",
                context=req.get("context"),
                data={"request_id": req["request_id"], "source": req["source"], "kind": req["kind"]},
            )
        return expired_items

    def enqueue(self, raw: dict, *, transport: str = "http", now_s: float | None = None) -> tuple[dict, bool]:
        now = float(time.time() if now_s is None else now_s)
        req = normalize_interaction_request(raw, now_s=now, allow_generated_id=True)
        req_id = req["request_id"]
        self.prune_expired(now)
        with self._lock:
            existing = self._pending.get(req_id)
            if existing is not None:
                # Preserve original created_at when producer refreshes an already-pending request.
                req["created_at"] = existing["created_at"]
                changed = (
                    existing.get("title") != req.get("title")
                    or existing.get("summary") != req.get("summary")
                    or existing.get("urgency") != req.get("urgency")
                )
                self._pending[req_id] = req
                created = False
            else:
                if len(self._pending) >= self.max_pending:
                    # Evict lowest-priority oldest entry so safety/blocking items are never dropped first.
                    ordered = sort_interactions(list(self._pending.values()))
                    self._pending.pop(ordered[-1]["request_id"], None)
                self._pending[req_id] = req
                self._resolved_by_id.pop(req_id, None)
                created = True
                changed = True

        if created or changed:
            self._audit(
                "human.interaction.requested",
                f"{transport}:{req['source']}",
                f"请求人工介入：{req['title']}",
                level="warn" if req["urgency"] in ("safety", "blocking") else "info",
                context=req.get("context"),
                data={
                    "request_id": req_id,
                    "source": req["source"],
                    "route": req["route"],
                    "kind": req["kind"],
                    "urgency": req["urgency"],
                    "visual_hint": req["visual_hint"],
                    "option_ids": [opt["id"] for opt in req.get("options") or []],
                    "allow_free_text": req["allow_free_text"],
                    "transport": transport,
                },
            )
        return req, created

    def cancel(self, request_id: str, *, reason: str = "canceled", now_s: float | None = None) -> dict | None:
        now = float(time.time() if now_s is None else now_s)
        with self._lock:
            req = self._pending.pop(request_id, None)
            if req is None:
                return None
            record = {
                "schema_version": SCHEMA_VERSION,
                "request_id": request_id,
                "status": "canceled",
                "reason": str(reason)[:160],
                "request": req,
                "response": None,
                "resolved_at": now,
            }
            self._store_resolved(record)
        self._audit(
            "human.interaction.canceled",
            f"hil:{req['source']}",
            f"人机协同请求已撤销：{req['title']}",
            level="info",
            context=req.get("context"),
            data={"request_id": request_id, "reason": record["reason"]},
        )
        return record

    def get_pending(self, request_id: str, *, now_s: float | None = None) -> dict | None:
        self.prune_expired(now_s)
        with self._lock:
            item = self._pending.get(request_id)
            return dict(item) if item is not None else None

    def respond(
        self,
        raw: dict,
        *,
        now_s: float | None = None,
        dispatch_result: dict | None = None,
        allow_external_projection: bool = False,
    ) -> dict:
        now = float(time.time() if now_s is None else now_s)
        self.prune_expired(now)
        if not isinstance(raw, dict):
            raise InteractionValidationError(
                "interaction response must be a JSON object",
                code="interaction.invalid_response",
            )
        req_id = raw.get("request_id")
        with self._lock:
            req = self._pending.get(req_id) if isinstance(req_id, str) else None
            if req is None and isinstance(req_id, str) and req_id in self._resolved_by_id:
                prev = self._resolved_by_id[req_id]
                if not allow_external_projection or prev.get("request", {}).get("route") == "interaction_hub":
                    raise InteractionConflictError(f"interaction {req_id} is already {prev.get('status', 'resolved')}")
            if req is None and not allow_external_projection:
                raise InteractionNotFoundError(f"pending interaction not found: {req_id}")

            response = normalize_interaction_response(raw, request=req, now_s=now)
            if req is not None:
                self._pending.pop(req["request_id"], None)

            record = {
                "schema_version": SCHEMA_VERSION,
                "request_id": response["request_id"],
                "status": "resolved",
                "request": req or {
                    "request_id": response["request_id"],
                    "source": raw.get("source") or response["route"],
                    "source_label": raw.get("source_label") or response["route"],
                    "route": response["route"],
                    "title": str(raw.get("title") or response["request_id"])[:120],
                    "context": response["context"],
                },
                "response": response,
                "dispatch": dispatch_result,
                "resolved_at": now,
            }
            self._store_resolved(record)

        if req is not None and req.get("route") == "interaction_hub":
            self._publish_ros_response(response)

        summary_choice = response.get("option_label") or response.get("option_id") or ""
        text_preview = response.get("text") or ""
        if len(text_preview) > 160:
            text_preview = text_preview[:159] + "…"
        detail_parts = [p for p in (summary_choice, text_preview) if p]
        detail_suffix = " · ".join(detail_parts) if detail_parts else "已确认"
        req_title = (record.get("request") or {}).get("title") or response["request_id"]
        self._audit(
            "human.interaction.responded",
            f"operator:{response['route']}",
            f"已回复「{req_title}」：{detail_suffix}",
            level="info",
            context=response.get("context"),
            data={
                "request_id": response["request_id"],
                "route": response["route"],
                "option_id": response.get("option_id"),
                "option_label": response.get("option_label"),
                "text": text_preview,
                "actor": response.get("actor"),
            },
        )
        return record

    def list_state(
        self,
        *,
        now_s: float | None = None,
        request_id: str | None = None,
        extra_pending: list[dict] | None = None,
    ) -> dict:
        self.prune_expired(now_s)
        with self._lock:
            merged: dict[str, dict] = {}
            for item in extra_pending or []:
                if isinstance(item, dict) and item.get("request_id"):
                    merged[item["request_id"]] = item
            for req_id, item in self._pending.items():
                merged[req_id] = item
            pending = sort_interactions(list(merged.values()))
            recent = list(self._resolved)
            match = None
            if request_id:
                if request_id in merged:
                    match = {"status": "pending", "request": merged[request_id], "response": None}
                elif request_id in self._resolved_by_id:
                    match = self._resolved_by_id[request_id]
        result = {
            "schema_version": SCHEMA_VERSION,
            "pending": pending,
            "recent_resolved": recent,
            "summary": interaction_summary(pending, recent),
        }
        if request_id:
            result["match"] = match
        return result

    def summary(self, now_s: float | None = None) -> dict:
        self.prune_expired(now_s)
        with self._lock:
            return interaction_summary(list(self._pending.values()), list(self._resolved))

    def _on_ros_request(self, msg):
        raw_text = getattr(msg, "data", "")
        if not isinstance(raw_text, str) or not raw_text or len(raw_text.encode("utf-8", errors="ignore")) > MAX_ROS_PAYLOAD_BYTES:
            self._warn_invalid_ros("oversized or empty ROS interaction payload")
            return
        try:
            payload = json.loads(raw_text)
            if not isinstance(payload, dict):
                raise ValueError("ROS interaction message must be a JSON object")
            if payload.get("action") == "cancel" and isinstance(payload.get("request_id"), str):
                self.cancel(payload["request_id"], reason=str(payload.get("reason") or "producer_canceled"))
            else:
                self.enqueue(payload, transport="ros")
        except (ValueError, InteractionValidationError) as exc:
            self._warn_invalid_ros(str(exc))

    def _warn_invalid_ros(self, reason: str):
        now = time.monotonic()
        if now - self._last_invalid_warn_mono >= 10.0:
            self._last_invalid_warn_mono = now
            self._audit(
                "human.interaction.invalid",
                "ros:" + ROS_REQUEST_TOPIC,
                "已丢弃无效的人机协同 ROS 请求",
                level="warn",
                data={"reason": reason[:180], "topic": ROS_REQUEST_TOPIC},
            )
