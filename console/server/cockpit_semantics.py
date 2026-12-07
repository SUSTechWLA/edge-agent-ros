"""Short-lived, read-only projection of the survey semantic observation wire format."""
from collections import deque
import json
import math
import re
import sys
import threading
import time
from edge_contracts.scene_graph import validate_entity_binding


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and value.strip() == value


def _finite(value):
    return type(value) in (float, int) and -sys.float_info.max <= value <= sys.float_info.max


class SemanticObservations:
    def __init__(self, topic):
        self.topic = topic
        self._recent = deque(maxlen=32)
        self._lock = threading.Lock()

    def reset_time(self):
        with self._lock:
            self._recent.clear()

    def receive(self, message, source_now):
        raw = message.data
        if not isinstance(raw, str) or len(raw) > 8192:
            return
        try:
            row = json.loads(raw)
        except (ValueError, RecursionError):
            return
        if not isinstance(row, dict):
            return
        point = row.get("point")
        pose = row.get("pose")
        stamp = row.get("stamp_s")
        if (not all(_text(row.get(key), limit) for key, limit in
                    (("frame", 128), ("label", 64), ("source_id", 200), ("source_kind", 64)))
                or not isinstance(point, list) or len(point) != 2 or not all(_finite(v) for v in point)
                or not isinstance(pose, list) or len(pose) != 3 or not all(_finite(v) for v in pose)
                or math.dist(point, pose[:2]) > 12
                or not _finite(stamp) or stamp <= 0 or not _finite(source_now) or not 0 <= source_now - stamp <= 3
                or not _finite(row.get("confidence")) or not 0 <= row["confidence"] <= 1
                or not isinstance(row.get("evidence_ref"), str) or not re.fullmatch("[a-f0-9]{64}", row["evidence_ref"])):
            return
        item = {k: row[k] for k in ("label", "frame", "point", "source_id", "source_kind",
                                     "stamp_s", "confidence", "evidence_ref")}
        ref = row.get("map_ref") if isinstance(row.get("map_ref"), dict) else {}
        claimed = row.get("entity_binding", {
            "entity_id": row.get("entity_id"), "label": row["label"],
            "map_id": row.get("map_id", ref.get("id")),
            "map_revision": row.get("map_revision", ref.get("revision")),
        })
        try:
            binding = validate_entity_binding(claimed)
        except ValueError:
            binding = None
        if binding and binding["label"] == row["label"]:
            item.update(binding)
        with self._lock:
            if any(previous["evidence_ref"] == item["evidence_ref"] for _, previous in self._recent):
                return
            self._recent.append((time.monotonic(), dict(item, topic=self.topic)))

    def registered(self, sources, now, source_now):
        if not _finite(source_now) or source_now <= 0:
            return []
        stamps = {}
        for name in ("pose", "odom"):
            source = sources.get(name) or {}
            pose = source.get("data") or {}
            if (source.get("fresh") is True and _finite(source.get("stamp_s"))
                    and _text(pose.get("frame"), 128) and _finite(pose.get("x")) and _finite(pose.get("y"))):
                stamps.setdefault(pose["frame"], source["stamp_s"])
        with self._lock:
            rows = list(self._recent)
        result = []
        for received, item in reversed(rows):
            stamp = stamps.get(item["frame"])
            if (stamp is None or not 0 <= now - received <= 3 or not 0 <= source_now - item["stamp_s"] <= 3
                    or not 0 <= stamp - item["stamp_s"] <= 3):
                continue
            result.append(item)
        return result
