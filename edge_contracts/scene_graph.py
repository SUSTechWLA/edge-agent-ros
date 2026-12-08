"""Hierarchical global semantic scene graph contracts & deterministic query resolver (SDD-079).

Stdlib-only contract module (no ROS/numpy/third-party imports) enforcing:
  1. Hard isolation of transient dynamic objects (never persisted into global maps),
  2. Multi-instance static entities organized under Building -> Floor -> Zone -> Entity,
  3. Four-stage deterministic natural-language query funnel (0-LLM fast path):
     - Fungible resources (charging dock, exit, elevator, restroom) -> nearest reachable via walk_graph,
       with automatic fallback when the nearest instance is busy/unavailable,
     - Specific entities (meeting room, workstation, shelf) -> exact OCR/zone/attribute match or bounded
       Top-K disambiguation candidates (zero hallucinated guesses),
     - Batch/coverage requests ("all fire hydrants on 2F") -> resolved_set for topological patrol.
"""
from __future__ import annotations

import hashlib
import heapq
import math
import re
import unicodedata
from typing import Any

MAX_SCENE_ENTITIES = 2048
MAX_SCENE_ZONES = 256
MAX_DISAMBIGUATION_CANDIDATES = 8

# Dynamic / transient categories that MUST NEVER be persisted into global maps.
DYNAMIC_TRANSIENT_CATEGORIES: frozenset[str] = frozenset({
    "person",
    "pedestrian",
    "human",
    "crowd",
    "cart",
    "trolley",
    "vehicle",
    "car",
    "bicycle",
    "bike",
    "scooter",
    "pet",
    "dog",
    "cat",
    "temporary_box",
    "cardboard_box",
    "chair_movable",
    "dynamic_obstacle",
    "dynamic_moving",
})

# Fungible facility categories: when user says "go to a charging dock / exit / restroom"
# without specifying an instance ID/OCR, deterministically select the topologically nearest available.
FUNGIBLE_CATEGORIES: frozenset[str] = frozenset({
    "charging_dock",
    "exit",
    "entrance",
    "elevator",
    "restroom",
    "trash_bin",
    "water_dispenser",
    "fire_extinguisher",
    "first_aid",
    "waiting_area",
    "parking_bay",
})

# Canonical category synonym map (CN + EN -> canonical snake_case category).
CATEGORY_SYNONYMS: dict[str, str] = {
    # Dynamic transient
    "person": "person",
    "pedestrian": "person",
    "human": "person",
    "行人": "person",
    "人": "person",
    "路人": "person",
    "员工": "person",
    "cart": "cart",
    "trolley": "cart",
    "推车": "cart",
    "手推车": "cart",
    "小推车": "cart",
    "vehicle": "vehicle",
    "car": "vehicle",
    "车辆": "vehicle",
    "汽车": "vehicle",
    "自行车": "bicycle",
    "电动车": "scooter",
    "pet": "pet",
    "dog": "pet",
    "cat": "pet",
    "宠物": "pet",
    "临时箱子": "temporary_box",
    "快递箱": "temporary_box",
    "纸箱": "temporary_box",
    "movable_chair": "chair_movable",
    "dynamic_obstacle": "dynamic_obstacle",
    "dynamic_moving": "dynamic_moving",
    "动态障碍": "dynamic_obstacle",
    # Static fungible facilities
    "charging_dock": "charging_dock",
    "chargingdock": "charging_dock",
    "charger": "charging_dock",
    "charging_station": "charging_dock",
    "chargingstation": "charging_dock",
    "充电桩": "charging_dock",
    "充电座": "charging_dock",
    "充电站": "charging_dock",
    "充电": "charging_dock",
    "exit": "exit",
    "gate": "exit",
    "出口": "exit",
    "安全出口": "exit",
    "大门": "exit",
    "entrance": "entrance",
    "入口": "entrance",
    "elevator": "elevator",
    "lift": "elevator",
    "电梯": "elevator",
    "电梯口": "elevator",
    "restroom": "restroom",
    "toilet": "restroom",
    "wc": "restroom",
    "洗手间": "restroom",
    "卫生间": "restroom",
    "厕所": "restroom",
    "trash_bin": "trash_bin",
    "垃圾桶": "trash_bin",
    "垃圾站": "trash_bin",
    "water_dispenser": "water_dispenser",
    "饮水机": "water_dispenser",
    "茶水间": "water_dispenser",
    "waiting_area": "waiting_area",
    "等候点": "waiting_area",
    "等候区": "waiting_area",
    # Static unique/specific facilities & landmarks
    "meeting_room": "meeting_room",
    "conference_room": "meeting_room",
    "会议室": "meeting_room",
    "fire_hydrant": "fire_hydrant",
    "firehydrant": "fire_hydrant",
    "firehydrants": "fire_hydrant",
    "hydrant": "fire_hydrant",
    "hydrants": "fire_hydrant",
    "消防栓": "fire_hydrant",
    "消火栓": "fire_hydrant",
    "fire_extinguisher": "fire_extinguisher",
    "extinguisher": "fire_extinguisher",
    "灭火器": "fire_extinguisher",
    "shelf": "shelf",
    "rack": "shelf",
    "货架": "shelf",
    "workstation": "workstation",
    "desk": "workstation",
    "工位": "workstation",
    "office": "office",
    "办公室": "office",
    "reception": "reception",
    "前台": "reception",
    "lobby": "lobby",
    "门厅": "lobby",
    "大厅": "lobby",
    "lab": "lab",
    "实验室": "lab",
    "warehouse": "warehouse",
    "仓库": "warehouse",
    "door": "door",
    "门": "door",
    "glass_door": "glass_door",
    "玻璃门": "glass_door",
    "sign": "sign",
    "路牌": "sign",
    "标牌": "sign",
}

_CN_FLOOR_MAP: dict[str, str] = {
    "一": "1F", "二": "2F", "三": "3F", "四": "4F", "五": "5F",
    "六": "6F", "七": "7F", "八": "8F", "九": "9F", "十": "10F",
    "负一": "B1", "地下一": "B1", "负二": "B2", "地下二": "B2",
}

_KNOWN_ATTRIBUTES: tuple[str, ...] = (
    "靠窗", "靠门", "玻璃门", "拐角", "角落", "红色", "蓝色", "绿色", "白色",
    "大", "小", "东侧", "西侧", "南侧", "北侧", "快充", "慢充", "绿植",
    "window", "corner", "glass", "red", "blue", "fast",
)

_BATCH_TOKENS: tuple[str, ...] = ("所有", "全部", "每个", "各个", "逐个", "遍历", "巡检", "all ", "every ")
_NEAREST_TOKENS: tuple[str, ...] = ("最近", "就近", "附近", "旁边", "nearest", "closest", "nearby")

_FLOOR_RE = re.compile(r"(?:(B\d+)|(\d{1,2})\s*[fF层楼]|(?:[fF])(\d{1,2})|(负一|负二|地下一|地下二|[一二三四五六七八九十])[层楼])")
_BUILDING_RE = re.compile(r"([A-Za-z]\s*[栋座区馆]|[一二三四五六七八九十\d]+\s*号[楼栋区]|教学楼|实验楼|办公楼|宿舍楼|仓库[A-Za-z\d]?)")
_CN_DIGIT_MAP: dict[str, int] = {
    "零": 0, "〇": 0,
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9,
}
_GENERIC_ENTITY_NOUNS: tuple[str, ...] = ("设施", "设备", "地标", "点位", "目标", "站点", "地方", "区域", "facilities", "landmarks", "places")
_OCR_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])([A-Za-z]{2,8}-[A-Za-z0-9]{1,4})(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])([A-Za-z]{1,2}[-]?\d{2,4})(?![A-Za-z0-9])"
    r"|(?<!\d)(\d+)\s*号(?:桩|梯|门|位|架|室|消防栓|充电桩)?"
    r"|([零〇一二两三四五六七八九十百千万亿]+)\s*号(?:桩|梯|门|位|架|室|消防栓|充电桩)?"
    r"|#(\d{1,4})(?!\d))"
)


def _parse_cn_number(token: str) -> str | None:
    """Parse Chinese numerals up to 999 (e.g. '一'->'1', '十'->'10', '十一'->'11', '二十三'->'23', '一百零五'->'105')."""
    s = str(token or "").strip()
    if not s:
        return None
    if all(ch in _CN_DIGIT_MAP for ch in s):
        if len(s) == 1:
            return str(_CN_DIGIT_MAP[s])
        # Positional digits like '一一' -> 11, '一零二' -> 102
        return str(int("".join(str(_CN_DIGIT_MAP[ch]) for ch in s)))
    total = 0
    rest = s
    if "百" in rest:
        left, rest = rest.split("百", 1)
        if left == "":
            hundreds = 1
        elif len(left) == 1 and left in _CN_DIGIT_MAP:
            hundreds = _CN_DIGIT_MAP[left]
        else:
            return None
        total += hundreds * 100
        rest = rest.lstrip("零〇")
    if "十" in rest:
        left, rest = rest.split("十", 1)
        if left == "":
            tens = 1
        elif len(left) == 1 and left in _CN_DIGIT_MAP:
            tens = _CN_DIGIT_MAP[left]
        else:
            return None
        total += tens * 10
        rest = rest.lstrip("零〇")
    if rest:
        if len(rest) == 1 and rest in _CN_DIGIT_MAP:
            total += _CN_DIGIT_MAP[rest]
        else:
            return None
    return str(total) if total > 0 else None


def _entity_numeric_codes(ent: dict[str, Any]) -> set[int]:
    nums = {int(d) for d in re.findall(r"\d+", str(ent.get("ocr_text") or "")) if len(d) <= 8}
    parts = [str(ent.get("ocr_text") or ""), str(ent.get("name") or ""), *(str(a or "") for a in (ent.get("aliases") or []))]
    for text in parts:
        for m in _OCR_RE.finditer(text):
            digits = m.group(3) or m.group(5)
            if digits and len(digits) <= 8:
                nums.add(int(digits))
            if m.group(4):
                parsed = _parse_cn_number(m.group(4))
                if parsed and parsed.isdigit():
                    nums.add(int(parsed))
    return nums


def _ocr_matches_entity(q_ocr: str, ent: dict[str, Any]) -> bool:
    e_ocr = str(ent.get("ocr_text") or "").upper()
    if q_ocr.isdigit():
        return len(q_ocr) <= 8 and int(q_ocr) in _entity_numeric_codes(ent)
    if e_ocr == q_ocr:
        return True
    ocr_hay = " ".join(str(x or "") for x in (e_ocr, ent.get("name"), *(ent.get("aliases") or []))).upper()
    return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(q_ocr)}(?![A-Za-z0-9])", ocr_hay))


_NAV_PREFIX_STRIP_RE = re.compile(
    r"^(?:请|麻烦|帮我|请你|带我|我要|我想|先|把车|依次|"
    r"前往|去往|去看看|过去看看|去|到|返回|回到|导航到|开到|开去|走到|移动到|驶向|驶到|巡航|巡访|巡查一下|巡检一下|巡查|巡视|巡检|靠近查看|靠近)+"
)
_SPATIAL_TAIL_RE = re.compile(r"^(?:附近|旁边|周边|门口|入口|处|边上|前面|后面|左侧|右侧|东侧|西侧|南侧|北侧|内|里|中|区域|地区|区)*$")


def _residual_target_after_scope(
    raw_norm: str,
    *,
    zone_norm: str,
    q_zone: str,
    q_bldg: str,
    q_floor: str | None,
    q_env: str | None,
    q_attrs: list[str],
) -> str:
    """Return any unresolved target noun left after removing navigation verbs and matched scope tokens."""
    rem = _NAV_PREFIX_STRIP_RE.sub("", raw_norm)
    scope_tokens = [zone_norm]
    if q_zone:
        scope_tokens.extend([q_zone + "区", q_zone])
    if q_bldg:
        scope_tokens.append(q_bldg)
    if q_floor:
        scope_tokens.append(_norm_text(q_floor))
        rem = _FLOOR_RE.sub("", rem)
    if q_env == "indoor":
        scope_tokens.append("室内")
    elif q_env == "outdoor":
        scope_tokens.append("室外")
    elif q_env == "transition":
        scope_tokens.append("过渡区")
    scope_tokens.extend(q_attrs)
    for tok in sorted({t for t in scope_tokens if t}, key=len, reverse=True):
        rem = rem.replace(tok, "")
    rem = re.sub(r"(?:所有|全部|每个|各个|逐个|遍历|最近|就近|附近|旁边|周边|里面|内部|的|里|内|中|处)", "", rem)
    return rem.strip()


_EXPLICIT_ENTITY_ID_RE = re.compile(
    r"(?:\[\s*#([A-Za-z0-9_.:-]{3,80})\s*\]|\b(poi-[a-f0-9]{8,32}|ent-[A-Za-z0-9_.-]{3,64})\b)",
    re.I,
)


def _norm_text(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def canonical_category(raw: str | None) -> str:
    """Normalize a Chinese or English label/category into canonical snake_case."""
    if not raw or not isinstance(raw, str):
        return ""
    norm = _norm_text(raw)
    if norm in CATEGORY_SYNONYMS:
        return CATEGORY_SYNONYMS[norm]
    raw_low = unicodedata.normalize("NFKC", raw).strip().casefold().replace("-", "_").replace(" ", "_")
    if raw_low in CATEGORY_SYNONYMS:
        return CATEGORY_SYNONYMS[raw_low]
    # Substring match longest synonym first so "玻璃门" matches before "门", "消防栓" matches "东区消防栓".
    for token in sorted(CATEGORY_SYNONYMS, key=len, reverse=True):
        if len(token) >= 2 and token in norm:
            return CATEGORY_SYNONYMS[token]
    return raw_low


def is_dynamic_transient(label_or_category: str | None) -> bool:
    """Return True if an observation represents a transient dynamic object forbidden from global maps."""
    cat = canonical_category(label_or_category)
    return cat in DYNAMIC_TRANSIENT_CATEGORIES


def is_fungible_category(category: str | None) -> bool:
    """Return True if instances of this category are interchangeable (e.g., charging docks, exits)."""
    cat = canonical_category(category)
    return cat in FUNGIBLE_CATEGORIES


def normalize_floor(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    m = _FLOOR_RE.search(raw)
    if not m:
        s = raw.strip().upper()
        if re.fullmatch(r"(?:B\d+|\d{1,2}F)", s):
            return s
        return None
    if m.group(1):
        return m.group(1).upper()
    if m.group(2):
        return f"{int(m.group(2))}F"
    if m.group(3):
        return f"{int(m.group(3))}F"
    if m.group(4):
        return _CN_FLOOR_MAP.get(m.group(4))
    return None


def _finite_xy(val: Any) -> bool:
    return (
        isinstance(val, (list, tuple))
        and len(val) >= 2
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in val[:2])
    )


def _point_in_polygon(pt: tuple[float, float], polygon: list[list[float]]) -> bool:
    if len(polygon) < 3:
        return False
    x, y = pt
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = float(polygon[i][0]), float(polygon[i][1])
        xj, yj = float(polygon[j][0]), float(polygon[j][1])
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def assign_zone_for_point(
    point_xy: list[float] | tuple[float, float],
    zones: list[dict[str, Any]],
    *,
    floor: str | None = None,
) -> dict[str, Any] | None:
    """Assign an entity coordinate to its containing zone polygon, or nearest zone center within radius."""
    if not _finite_xy(point_xy) or not zones:
        return None
    px, py = float(point_xy[0]), float(point_xy[1])
    norm_f = normalize_floor(floor) if floor else None
    candidates = [z for z in zones if not norm_f or not z.get("floor") or normalize_floor(z.get("floor")) == norm_f]
    if not candidates:
        candidates = list(zones)
    for z in candidates:
        poly = z.get("polygon_xy") or z.get("polygon")
        if isinstance(poly, list) and len(poly) >= 3 and _point_in_polygon((px, py), poly):
            return z
        b = z.get("bounds")
        if (
            isinstance(b, (list, tuple))
            and len(b) == 4
            and all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in b)
            and float(b[0]) <= px <= float(b[2])
            and float(b[1]) <= py <= float(b[3])
        ):
            return z
    best: tuple[float, dict[str, Any]] | None = None
    for z in candidates:
        ctr = z.get("center_xy")
        if not _finite_xy(ctr):
            continue
        d = math.hypot(px - float(ctr[0]), py - float(ctr[1]))
        max_r = float(z.get("radius_m") or 25.0)
        if d <= max_r and (best is None or d < best[0]):
            best = (d, z)
    return best[1] if best is not None else None


def topological_distance_m(
    start_xy: list[float] | tuple[float, float] | None,
    goal_xy: list[float] | tuple[float, float] | None,
    walk_graph: dict[str, Any] | None,
) -> tuple[float, bool]:
    """Compute shortest-path distance over walk_graph; returns `(distance_m, topo_connected)`.

    Falls back cleanly to Euclidean distance with `topo_connected=False` when walk_graph is absent
    or disconnected, so big-facility nearest selection always respects real corridor topology first.
    """
    if not _finite_xy(start_xy) or not _finite_xy(goal_xy):
        return float("inf"), False
    sx, sy = float(start_xy[0]), float(start_xy[1])
    gx, gy = float(goal_xy[0]), float(goal_xy[1])
    euclid = math.hypot(gx - sx, gy - sy)
    if not isinstance(walk_graph, dict):
        return round(euclid, 3), False

    raw_nodes = walk_graph.get("nodes")
    raw_edges = walk_graph.get("edges")
    if not raw_nodes or not isinstance(raw_edges, (list, tuple)):
        return round(euclid, 3), False

    # Support both dict-keyed nodes ({id: {x, y}}) and list-of-dicts ([{id, x, y}] or [{id, xy}]).
    coords: dict[str, tuple[float, float]] = {}
    if isinstance(raw_nodes, dict):
        for nid, info in raw_nodes.items():
            if isinstance(info, dict):
                if _finite_xy([info.get("x"), info.get("y")]):
                    coords[str(nid)] = (float(info["x"]), float(info["y"]))
                elif _finite_xy(info.get("xy")):
                    coords[str(nid)] = (float(info["xy"][0]), float(info["xy"][1]))
            elif _finite_xy(info):
                coords[str(nid)] = (float(info[0]), float(info[1]))
    elif isinstance(raw_nodes, list):
        for row in raw_nodes:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            nid = str(row["id"])
            if _finite_xy([row.get("x"), row.get("y")]):
                coords[nid] = (float(row["x"]), float(row["y"]))
            elif _finite_xy(row.get("xy")):
                coords[nid] = (float(row["xy"][0]), float(row["xy"][1]))
    if len(coords) < 2:
        return round(euclid, 3), False

    adj: dict[str, list[tuple[str, float]]] = {nid: [] for nid in coords}
    for edge in raw_edges:
        u = v = None
        w = None
        if isinstance(edge, (list, tuple)) and len(edge) >= 2:
            u, v = str(edge[0]), str(edge[1])
            if len(edge) >= 3 and isinstance(edge[2], (int, float)) and math.isfinite(float(edge[2])):
                w = max(0.0, float(edge[2]))
        elif isinstance(edge, dict):
            u = str(edge.get("from") or edge.get("u") or edge.get("a") or "")
            v = str(edge.get("to") or edge.get("v") or edge.get("b") or "")
            if isinstance(edge.get("weight_m"), (int, float)) and math.isfinite(float(edge["weight_m"])):
                w = max(0.0, float(edge["weight_m"]))
            elif isinstance(edge.get("length_m"), (int, float)) and math.isfinite(float(edge["length_m"])):
                w = max(0.0, float(edge["length_m"]))
        if u in coords and v in coords and u != v:
            if w is None:
                w = math.hypot(coords[v][0] - coords[u][0], coords[v][1] - coords[u][1])
            adj[u].append((v, w))
            adj[v].append((u, w))

    # Snap start and goal to nearest graph node (if within 15 m).
    s_node, s_snap = min(((nid, math.hypot(cx - sx, cy - sy)) for nid, (cx, cy) in coords.items()), key=lambda x: x[1])
    g_node, g_snap = min(((nid, math.hypot(cx - gx, cy - gy)) for nid, (cx, cy) in coords.items()), key=lambda x: x[1])
    if s_snap > 15.0 or g_snap > 15.0:
        return round(euclid, 3), False
    if s_node == g_node:
        return round(euclid, 3), True

    dist_map: dict[str, float] = {s_node: 0.0}
    pq: list[tuple[float, str]] = [(0.0, s_node)]
    while pq:
        cur_d, cur = heapq.heappop(pq)
        if cur == g_node:
            return round(s_snap + cur_d + g_snap, 3), True
        if cur_d > dist_map.get(cur, float("inf")):
            continue
        for nxt, w in adj.get(cur, ()):
            nd = cur_d + w
            if nd < dist_map.get(nxt, float("inf")):
                dist_map[nxt] = nd
                heapq.heappush(pq, (nd, nxt))
    return round(euclid, 3), False


def parse_natural_language_scene_query(
    query: str | dict[str, Any],
    *,
    robot_pose: list[float] | tuple[float, float] | None = None,
    unavailable_entity_ids: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Deterministic 0-LLM slot extractor turning Chinese/English NL into a structured SceneQuery."""
    if isinstance(query, dict):
        raw_text = str(query.get("raw_text") or query.get("query") or "").strip()
        parsed = dict(query)
        parsed.setdefault("raw_text", raw_text)
        if robot_pose is not None and not parsed.get("robot_pose"):
            parsed["robot_pose"] = list(robot_pose)
        if unavailable_entity_ids is not None and not parsed.get("unavailable_entity_ids"):
            parsed["unavailable_entity_ids"] = list(unavailable_entity_ids)
        if parsed.get("category"):
            parsed["category"] = canonical_category(parsed["category"])
        if parsed.get("scope_floor"):
            parsed["scope_floor"] = normalize_floor(parsed["scope_floor"]) or parsed["scope_floor"]
        if parsed.get("entity_id") and not parsed.get("explicit_entity_id"):
            parsed["explicit_entity_id"] = str(parsed["entity_id"]).strip()
        parsed.setdefault("policy", "auto")
        parsed.setdefault("attributes", [])
        return parsed

    raw_text = str(query or "").strip()
    id_match = _EXPLICIT_ENTITY_ID_RE.search(raw_text)
    explicit_entity_id = (id_match.group(1) or id_match.group(2)) if id_match else None
    cleaned_for_slots = _EXPLICIT_ENTITY_ID_RE.sub(" ", raw_text).strip()
    norm = _norm_text(cleaned_for_slots)

    policy = "auto"
    if any(tok in norm or tok in cleaned_for_slots.casefold() for tok in _BATCH_TOKENS):
        policy = "all"
    elif any(tok in norm or tok in cleaned_for_slots.casefold() for tok in _NEAREST_TOKENS):
        policy = "nearest"

    environment = None
    for prefix, env_val in (("室内", "indoor"), ("室外", "outdoor"), ("过渡区", "transition")):
        if prefix in norm:
            environment = env_val
            break

    scope_floor = normalize_floor(cleaned_for_slots)
    b_match = _BUILDING_RE.search(cleaned_for_slots)
    scope_building = b_match.group(1).replace(" ", "") if b_match else None

    ocr_code = None
    o_match = _OCR_RE.search(cleaned_for_slots)
    if o_match:
        cn_num = o_match.group(4)
        if cn_num:
            ocr_code = _parse_cn_number(cn_num) or cn_num
        else:
            ocr_code = next((g for g in o_match.groups() if g), None)
        if ocr_code:
            ocr_code = ocr_code.upper()

    attributes = [attr for attr in _KNOWN_ATTRIBUTES if attr in cleaned_for_slots.casefold() or attr in norm]

    # Extract category using synonym table
    category = ""
    for token in sorted(CATEGORY_SYNONYMS, key=len, reverse=True):
        if len(token) >= 2 and token in norm:
            category = CATEGORY_SYNONYMS[token]
            break

    # Extract optional zone hint (e.g. 东走廊, 西区, 门厅, 北侧, 林荫, 连廊, 枢纽, 广场)
    scope_zone = None
    for z_hint in (
        "林荫主干道", "中心广场", "连廊建筑", "北区枢纽",
        "走廊东侧", "走廊西侧", "走廊南侧", "走廊北侧",
        "东走廊", "西走廊", "南走廊", "北走廊", "东区", "西区", "南区", "北区",
        "门厅", "大厅", "走廊", "仓库", "广场", "林荫", "连廊", "枢纽",
    ):
        if z_hint in norm:
            scope_zone = z_hint
            break

    return {
        "raw_text": raw_text,
        "explicit_entity_id": explicit_entity_id,
        "category": category,
        "scope_building": scope_building,
        "scope_floor": scope_floor,
        "scope_zone": scope_zone,
        "environment": environment,
        "ocr_code": ocr_code,
        "attributes": attributes,
        "policy": policy,
        "robot_pose": list(robot_pose) if robot_pose is not None else None,
        "unavailable_entity_ids": list(unavailable_entity_ids) if unavailable_entity_ids else [],
    }


def build_scene_graph_from_markers(
    map_ref: dict[str, Any],
    markers: list[dict[str, Any]],
    *,
    zones: list[dict[str, Any]] | None = None,
    walk_graph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize flat semantic markers or rich multi-instance entities into a HierarchicalSceneGraph."""
    if not isinstance(markers, list) or len(markers) > MAX_SCENE_ENTITIES:
        raise ValueError("scene_entity_budget_exceeded")
    zone_list = list(zones or [])
    if len(zone_list) > MAX_SCENE_ZONES:
        raise ValueError("scene_zone_budget_exceeded")

    zones_by_id: dict[str, dict[str, Any]] = {}
    for z in zone_list:
        if isinstance(z, dict) and z.get("zone_id"):
            z_copy = dict(z)
            if z_copy.get("floor"):
                z_copy["floor"] = normalize_floor(z_copy["floor"]) or z_copy["floor"]
            zones_by_id[str(z_copy["zone_id"])] = z_copy

    entities: list[dict[str, Any]] = []
    rejected_dynamic: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row in markers:
        if not isinstance(row, dict) or not row.get("entity_id"):
            continue
        eid = str(row["entity_id"])
        if eid in seen_ids:
            continue
        cat = canonical_category(row.get("category") or row.get("name"))
        if is_dynamic_transient(cat) or is_dynamic_transient(row.get("name")):
            rejected_dynamic.append({
                "entity_id": eid,
                "name": row.get("name"),
                "category": cat,
                "reason": "dynamic_transient_forbidden_in_global_map",
            })
            continue
        seen_ids.add(eid)
        anchor = row.get("anchor") or row.get("anchor_xyz")
        parent_zone_id = row.get("parent_zone_id") or row.get("zone")
        zone_obj = zones_by_id.get(str(parent_zone_id)) if parent_zone_id else None
        if zone_obj is None and _finite_xy(anchor) and zone_list:
            zone_obj = assign_zone_for_point(anchor, zone_list, floor=row.get("floor"))
            if zone_obj is not None:
                parent_zone_id = zone_obj.get("zone_id")
        floor_val = normalize_floor(row.get("floor") or (zone_obj.get("floor") if zone_obj else None))
        building_val = row.get("building") or (zone_obj.get("building") if zone_obj else None)
        zone_label = row.get("zone_label") or (zone_obj.get("name") or zone_obj.get("label") if zone_obj else None)
        env_val = row.get("environment") or (zone_obj.get("environment") if zone_obj else None)
        ocr_val = row.get("ocr_text")
        if not ocr_val:
            m_ocr = _OCR_RE.search(str(row.get("name") or ""))
            if m_ocr:
                cn_num = m_ocr.group(4)
                if cn_num:
                    ocr_val = (_parse_cn_number(cn_num) or cn_num).upper()
                else:
                    ocr_val = next((g.upper() for g in m_ocr.groups() if g), None)
        fungible = bool(row["fungible"]) if "fungible" in row else is_fungible_category(cat)
        ent = {
            "entity_id": eid,
            "name": str(row.get("name") or eid),
            "category": cat or "landmark",
            "aliases": list(row.get("aliases") or []),
            "ocr_text": ocr_val,
            "parent_zone_id": parent_zone_id,
            "zone": parent_zone_id,
            "zone_label": zone_label,
            "building": building_val,
            "floor": floor_val,
            "environment": env_val,
            "fungible": fungible,
            "attributes": list(row.get("attributes") or []),
            "anchor": list(anchor) if _finite_xy(anchor) else None,
            "entrance_pose": list(row["entrance_pose"]) if row.get("entrance_pose") is not None else None,
            "state": str(row.get("state") or "proposed"),
            "reason": row.get("reason"),
            "source_kind": row.get("source_kind") or (
                row["observations"][0].get("source_kind")
                if isinstance(row.get("observations"), list) and row["observations"]
                else None
            ),
            "evidence_ref": row.get("evidence_ref") or (
                row["observations"][0].get("evidence_ref")
                if isinstance(row.get("observations"), list) and row["observations"]
                else None
            ),
            "observation_sources": (
                list(row["observation_sources"])
                if isinstance(row.get("observation_sources"), list)
                else [
                    {
                        "source_id": obs.get("source_id"),
                        "source_kind": obs.get("source_kind"),
                        "evidence_ref": obs.get("evidence_ref"),
                        "stamp_s": obs.get("stamp_s"),
                    }
                    for obs in (row.get("observations") or [])[:8]
                    if isinstance(obs, dict)
                ]
            ),
        }
        entities.append(ent)

    return {
        "schema_version": 1,
        "map_ref": dict(map_ref),
        "zones": list(zones_by_id.values()),
        "entities": entities,
        "walk_graph": walk_graph,
        "stats": {
            "zone_count": len(zones_by_id),
            "entity_count": len(entities),
            "confirmed_count": sum(1 for e in entities if e["state"] == "confirmed"),
            "rejected_dynamic_count": len(rejected_dynamic),
        },
        "rejected_dynamic": rejected_dynamic,
    }


def _entity_matches_query(ent: dict[str, Any], q: dict[str, Any]) -> tuple[bool, int]:
    """Return `(matched, specificity_score)` using deterministic lexical/category/scope/OCR/attribute rules."""
    explicit_id = q.get("explicit_entity_id")
    if explicit_id:
        return (True, 200) if explicit_id == ent.get("entity_id") else (False, 0)

    raw_norm = _norm_text(q.get("raw_text") or "")
    q_cat = q.get("category") or ""
    q_ocr = (q.get("ocr_code") or "").upper()
    q_floor = normalize_floor(q.get("scope_floor")) if q.get("scope_floor") else None
    q_bldg = _norm_text(q.get("scope_building") or "")
    q_zone = _norm_text(q.get("scope_zone") or "")
    q_env = q.get("environment")
    q_attrs = [_norm_text(a) for a in (q.get("attributes") or []) if a]

    # 1. Hard scope filters (environment, floor, building, zone)
    if q_env and ent.get("environment") and ent["environment"] != q_env:
        return False, 0
    if q_floor:
        e_floor = normalize_floor(ent.get("floor")) if ent.get("floor") else None
        if e_floor != q_floor:
            return False, 0
    if q_bldg:
        hay_bldg = _norm_text(" ".join(str(x or "") for x in (ent.get("building"), ent.get("zone_label"), ent.get("name"))))
        if q_bldg not in hay_bldg:
            return False, 0
    if q_zone:
        hay_zone = _norm_text(" ".join(str(x or "") for x in (ent.get("parent_zone_id"), ent.get("zone_label"), ent.get("name"), *ent.get("aliases", []))))
        if q_zone not in hay_zone:
            return False, 0

    # 2. Entity identity / OCR / category match
    e_ocr = str(ent.get("ocr_text") or "").upper()
    labels = [
        _norm_text(ent.get("name") or ""),
        *(_norm_text(a) for a in ent.get("aliases") or []),
        *([_norm_text(e_ocr)] if e_ocr else []),
    ]
    e_cats = {
        c for c in (canonical_category(ent.get("category")), canonical_category(ent.get("name"))) if c
    }

    score = 0
    matched_core = False

    exact_label_match = bool(raw_norm and (q.get("raw_text") == ent.get("entity_id") or raw_norm in labels))
    if q_cat and "的" in raw_norm and not exact_label_match:
        # A category in the reference landmark ("充电桩旁边的图书馆") cannot authorize going to that landmark.
        prefix, child = raw_norm.rsplit("的", 1)
        if child and not _SPATIAL_TAIL_RE.fullmatch(child) and any(
                token in prefix and category == q_cat for token, category in CATEGORY_SYNONYMS.items()):
            child_matches = any(label and label in child for label in labels) or any(
                token in child and category in e_cats for token, category in CATEGORY_SYNONYMS.items())
            if not child_matches:
                return False, 0
    if exact_label_match:
        matched_core = True
        score += 100
    if q_ocr:
        if _ocr_matches_entity(q_ocr, ent):
            matched_core = True
            score += 90
        else:
            return False, 0
    if q_cat:
        if q_cat in e_cats:
            matched_core = True
            score += 50
        elif not exact_label_match:
            return False, 0
    elif not matched_core and raw_norm:
        # Substring fallback against name/aliases/ocr, refusing to swallow an unmatched child noun (e.g. "建筑连廊入口的图书馆")
        label_matched = False
        for lbl in labels:
            if not lbl:
                continue
            if raw_norm in lbl:
                label_matched = True
                break
            if len(lbl) >= 2 and lbl in raw_norm:
                tail = raw_norm.split(lbl, 1)[1]
                if tail.startswith("的"):
                    child = tail[1:]
                    if child and not _SPATIAL_TAIL_RE.fullmatch(child):
                        continue
                label_matched = True
                break
        if label_matched:
            matched_core = True
            score += 40
        else:
            zone_norm = _norm_text(ent.get("zone_label") or "")
            residual = _residual_target_after_scope(
                raw_norm,
                zone_norm=zone_norm,
                q_zone=q_zone,
                q_bldg=q_bldg,
                q_floor=q_floor,
                q_env=q_env,
                q_attrs=q_attrs,
            )
            if q.get("policy") == "all" and (q_zone or q_bldg or q_floor) and residual in _GENERIC_ENTITY_NOUNS:
                matched_core = True
                score += 35
            elif not residual and zone_norm and (raw_norm == zone_norm or (q_zone and q_zone in zone_norm)):
                if ent.get("category") in ("landmark", "exit", "entrance"):
                    matched_core = True
                    score += 45
                elif not q.get("policy") or q.get("policy") == "all":
                    matched_core = True
                    score += 30

    if not matched_core:
        return False, 0

    # 3. Attribute filters (if user specified distinguishing attributes like "靠窗", "玻璃门")
    if q_attrs:
        ent_attr_hay = _norm_text(" ".join(
            str(x or "") for x in (
                *ent.get("attributes", []),
                ent.get("name"),
                ent.get("zone_label"),
                *ent.get("aliases", []),
            )
        ))
        matched_attrs = sum(1 for a in q_attrs if a in ent_attr_hay)
        if matched_attrs == 0:
            return False, 0
        score += 20 * matched_attrs

    return True, score


def resolve_scene_query(
    scene_graph: dict[str, Any],
    query: str | dict[str, Any],
    *,
    walk_graph: dict[str, Any] | None = None,
    robot_pose: list[float] | tuple[float, float] | None = None,
    unavailable_entity_ids: list[str] | set[str] | None = None,
    max_disambiguation: int = MAX_DISAMBIGUATION_CANDIDATES,
) -> dict[str, Any]:
    """Four-stage deterministic natural-language resolver over a HierarchicalSceneGraph (0-LLM).

    Returns a contract dict with `state` in:
      - `"resolved"`: single confirmed destination (with `entrance_pose` + `fallback_candidates`)
      - `"resolved_set"`: ordered confirmed entity collection for batch/coverage patrol
      - `"ambiguous"`: bounded Top-K candidates for UI/voice disambiguation or optional LLM rerank
      - `"all_unavailable"`: matched entities exist, but all are currently marked unavailable/busy
      - `"unconfirmed"`: only proposed (not multi-view confirmed) entities matched
      - `"unknown"`: no entity matched
    """
    q = parse_natural_language_scene_query(
        query,
        robot_pose=robot_pose,
        unavailable_entity_ids=unavailable_entity_ids,
    )
    wg = walk_graph if walk_graph is not None else scene_graph.get("walk_graph")
    r_pose = q.get("robot_pose")
    unavailable = {str(x) for x in (q.get("unavailable_entity_ids") or [])}
    map_ref = scene_graph.get("map_ref") or {}
    tags = re.findall(r"\[\s*#", q["raw_text"])
    if tags:
        named = [m.group(1) for m in _EXPLICIT_ENTITY_ID_RE.finditer(q["raw_text"]) if m.group(1)]
        if len(named) != len(tags) or set(named) != {q.get("explicit_entity_id")}:
            return dict(query=q["raw_text"], parsed_query=q, map_ref=map_ref, llm_used=False,
                        state="unknown", candidates=[], reason="entity_binding_mismatch")
    entities = scene_graph.get("entities") or []
    cap = max(1, min(int(max_disambiguation), 16))

    matched_rows: list[tuple[int, float, bool, dict[str, Any]]] = []
    for ent in entities:
        ok, spec_score = _entity_matches_query(ent, q)
        if not ok:
            continue
        target_xy = ent.get("entrance_pose") or ent.get("anchor")
        dist_m, topo_ok = topological_distance_m(r_pose, target_xy, wg)
        matched_rows.append((spec_score, dist_m, topo_ok, ent))

    base_out: dict[str, Any] = {
        "query": q["raw_text"],
        "parsed_query": q,
        "map_ref": map_ref,
        "llm_used": False,
    }

    if not matched_rows:
        return dict(base_out, state="unknown", candidates=[])

    # Separate confirmed vs proposed-only matches
    confirmed_rows = [r for r in matched_rows if r[3].get("state") == "confirmed" and r[3].get("entrance_pose") is not None]
    if not confirmed_rows:
        cands = [_public_candidate(ent, dist_m, topo_ok) for _, dist_m, topo_ok, ent in matched_rows[:cap]]
        return dict(base_out, state="unconfirmed", candidates=cands)

    # Sort deterministically: if robot_pose is given and policy is nearest/fungible, prefer topological distance
    # within the highest specificity tier; otherwise sort by (-specificity, topo_distance, entity_id).
    best_spec = max(r[0] for r in confirmed_rows)
    # Keep top specificity tier if exact name/OCR match clearly dominates generic category matches.
    if best_spec >= 150:
        tier_rows = [r for r in confirmed_rows if r[0] >= 150]
    elif best_spec >= 90:
        tier_rows = [r for r in confirmed_rows if r[0] >= 90]
    else:
        tier_rows = confirmed_rows

    tier_rows.sort(key=lambda r: (
        r[1] if math.isfinite(r[1]) else 1e9,
        -r[0],
        str(r[3].get("entity_id") or ""),
    ))

    # Filter out runtime-unavailable (e.g., occupied charging dock) instances while preserving audit trail.
    skipped_unavail = [str(r[3]["entity_id"]) for r in tier_rows if str(r[3]["entity_id"]) in unavailable]
    avail_rows = [r for r in tier_rows if str(r[3]["entity_id"]) not in unavailable]
    nearest = q.get("policy") == "nearest" or (
        q.get("policy") == "auto" and not q.get("ocr_code") and not q.get("explicit_entity_id")
        and all(r[3].get("fungible") for r in avail_rows)
    )
    if (nearest and _finite_xy(r_pose) and isinstance(wg, dict) and wg.get("nodes")
            and isinstance(wg.get("edges"), (list, tuple))):
        # Disconnected graph components otherwise contribute deceptively short straight-line distances.
        skipped_unavail.extend(str(r[3]["entity_id"]) for r in avail_rows if not r[2])
        avail_rows = [r for r in avail_rows if r[2]]

    if not avail_rows:
        cands = [_public_candidate(ent, dist_m, topo_ok) for _, dist_m, topo_ok, ent in tier_rows[:cap]]
        return dict(base_out, state="all_unavailable", candidates=cands, skipped_unavailable_ids=skipped_unavail)

    # Policy 1: Batch/coverage set ("巡检二楼所有消防栓")
    if q.get("policy") == "all":
        ordered = [_public_candidate(ent, dist_m, topo_ok) for _, dist_m, topo_ok, ent in avail_rows]
        return dict(
            base_out,
            state="resolved_set",
            selection_reason="batch_scope_coverage",
            count=len(ordered),
            entities=ordered,
            candidates=ordered,
            skipped_unavailable_ids=skipped_unavail,
        )

    # Policy 2: Single exact match
    if len(avail_rows) == 1:
        _, dist_m, topo_ok, winner = avail_rows[0]
        return _resolved_single(base_out, winner, dist_m, topo_ok, "unique_match", [], skipped_unavail)

    # Policy 3: Fungible resource OR explicit "nearest" -> auto-select topologically closest available
    if nearest:
        _, dist_m, topo_ok, winner = avail_rows[0]
        fallbacks = [_public_candidate(ent, d, t) for _, d, t, ent in avail_rows[1 : 1 + min(5, cap)]]
        reason = "nearest_requested" if q.get("policy") == "nearest" else "nearest_fungible_available"
        return _resolved_single(base_out, winner, dist_m, topo_ok, reason, fallbacks, skipped_unavail)

    # Policy 4: Specific entity with multiple candidates -> deterministic Top-K disambiguation (zero guessing!)
    cands = [_public_candidate(ent, dist_m, topo_ok) for _, dist_m, topo_ok, ent in avail_rows[:cap]]
    return dict(
        base_out,
        state="ambiguous",
        selection_reason="multiple_specific_candidates",
        total_matches=len(avail_rows),
        candidates=cands,
        omitted_count=max(0, len(avail_rows) - len(cands)),
        skipped_unavailable_ids=skipped_unavail,
    )


def _public_candidate(ent: dict[str, Any], dist_m: float, topo_ok: bool) -> dict[str, Any]:
    return {
        "entity_id": ent["entity_id"],
        "name": ent["name"],
        "category": ent.get("category"),
        "ocr_text": ent.get("ocr_text"),
        "building": ent.get("building"),
        "floor": ent.get("floor"),
        "zone": ent.get("parent_zone_id"),
        "zone_label": ent.get("zone_label"),
        "environment": ent.get("environment"),
        "fungible": bool(ent.get("fungible")),
        "attributes": list(ent.get("attributes") or []),
        "anchor": ent.get("anchor"),
        "entrance_pose": ent.get("entrance_pose"),
        "state": ent.get("state"),
        "source_kind": ent.get("source_kind"),
        "evidence_ref": ent.get("evidence_ref"),
        "observation_sources": list(ent.get("observation_sources") or []),
        "topo_distance_m": round(dist_m, 3) if math.isfinite(dist_m) else None,
        "topo_connected": bool(topo_ok),
    }


def _resolved_single(
    base_out: dict[str, Any],
    winner: dict[str, Any],
    dist_m: float,
    topo_ok: bool,
    reason: str,
    fallbacks: list[dict[str, Any]],
    skipped_unavail: list[str],
) -> dict[str, Any]:
    cand = _public_candidate(winner, dist_m, topo_ok)
    return dict(
        base_out,
        state="resolved",
        selection_reason=reason,
        entity_id=winner["entity_id"],
        name=winner["name"],
        category=winner.get("category"),
        ocr_text=winner.get("ocr_text"),
        building=winner.get("building"),
        floor=winner.get("floor"),
        zone=winner.get("parent_zone_id"),
        zone_label=winner.get("zone_label"),
        environment=winner.get("environment"),
        source_kind=winner.get("source_kind"),
        evidence_ref=winner.get("evidence_ref"),
        observation_sources=list(winner.get("observation_sources") or []),
        entrance_pose=winner["entrance_pose"],
        topo_distance_m=cand["topo_distance_m"],
        topo_connected=cand["topo_connected"],
        candidates=[cand],
        fallback_candidates=fallbacks,
        skipped_unavailable_ids=skipped_unavail,
    )


def stable_entity_id(map_id: str, category: str, anchor_xy: list[float] | tuple[float, float], ocr_text: str | None = None) -> str:
    """Deterministic instance ID stable across multi-instance clusters in large facilities."""
    gx = round(float(anchor_xy[0]) / 0.5)
    gy = round(float(anchor_xy[1]) / 0.5)
    seed = f"{map_id}/{canonical_category(category)}/{(ocr_text or '').upper()}/{gx}/{gy}"
    return "poi-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def validate_entity_binding(value):
    """A user's pick in one published map revision. Never infer a missing identity."""
    keys = {"entity_id", "label", "map_id", "map_revision"}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("entity_binding_mismatch: incomplete map selection")
    for key in ("map_id", "map_revision", "entity_id"):
        token = value[key]
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", token):
            raise ValueError("entity_binding_mismatch: invalid " + key)
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{3,80}", value["entity_id"]):
        raise ValueError("entity_binding_mismatch: invalid entity_id")
    label = value["label"]
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 128:
        raise ValueError("entity_binding_mismatch: invalid label")
    return dict(value)
