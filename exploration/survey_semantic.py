"""Ground place candidates from multiple registered observations and a matching free-space map."""

from collections import deque
import hashlib
import math
import re
from statistics import median
import unicodedata

from edge_contracts.occupancy import Grid, clearance_mask, finite
from edge_contracts.scene_graph import (
    MAX_SCENE_ENTITIES,
    assign_zone_for_point,
    build_scene_graph_from_markers,
    canonical_category,
    is_dynamic_transient,
    is_fungible_category,
    normalize_floor,
    resolve_scene_query,
    stable_entity_id,
)
from exploration.survey_strategy import xy


DIGEST = re.compile(r"[a-f0-9]{64}")


def identity(value, limit=120):
    return isinstance(value, str) and 0 < len(value) <= limit and value == value.strip() and value.isprintable()


def _yaw_pose(value):
    return isinstance(value, (list, tuple)) and len(value) == 3 and all(finite(v) for v in value)


def _norm(value):
    return unicodedata.normalize("NFKC", value).casefold()


def resolve_place(body):
    """Resolve a requested stop against the semantic layer (or HierarchicalSceneGraph, SDD-079/082) of one immutable map."""
    query, ref, markers = body["query"], body["map_ref"], body["semantic"]
    tagged = isinstance(query,str) and bool(re.search(r"\[\s*#",query))
    use_sg = tagged or isinstance(body.get("scene_graph"), dict) or bool(body.get("use_scene_graph"))
    max_markers = MAX_SCENE_ENTITIES if use_sg else 128
    if (not identity(query) or not isinstance(ref, dict) or not identity(ref.get("id"))
            or not identity(ref.get("frame")) or not isinstance(ref.get("revision"), str)
            or not DIGEST.fullmatch(ref["revision"]) or ref.get("digest") != ref["revision"]
            or not isinstance(markers, list) or len(markers) > max_markers):
        raise ValueError("invalid_place_query")
    if use_sg:
        sg_res = resolve_place_scene(body)
        # Preserve legacy exact-alias resolution when scene_graph returns unknown
        if (sg_res.get("state") != "unknown" or tagged or
                (sg_res.get("parsed_query") or {}).get("explicit_entity_id")):
            return sg_res
    def key(label):
        return "".join(_norm(label).split())

    text = key(query)
    environment = None
    place = text
    for prefix, kind in (("室内","indoor"), ("室外","outdoor"), ("过渡区","transition")):
        if text.startswith(prefix):
            environment, place = kind, text[len(prefix):].removeprefix("的")
            break
    matches = []
    ids = set()
    for marker in markers:
        if not isinstance(marker, dict) or not identity(marker.get("entity_id")):
            raise ValueError("invalid_place_catalog")
        aliases = marker.get("aliases", [])
        if (marker["entity_id"] in ids or not isinstance(aliases, list) or len(aliases) > 64
                or not all(identity(label) for label in [marker.get("name"), *aliases])
                or marker.get("state") not in ("confirmed","proposed")):
            raise ValueError("invalid_place_catalog")
        ids.add(marker["entity_id"])
        labels = {key(label) for label in [marker["name"], *aliases]}
        if text in labels or environment and place in labels:
            if environment is None or marker.get("environment") == environment:
                matches.append(marker)

    candidates = [{k:m.get(k) for k in ("entity_id","name","state","environment","zone","zone_label","source_kind")}
                  for m in matches]
    result = dict(query=query, map_ref=ref, candidates=candidates)
    if not matches:
        return dict(result, state="unknown")
    if len(matches) > 1:
        return dict(result, state="ambiguous")
    marker, = matches
    if marker["state"] != "confirmed":
        return dict(result, state="unconfirmed")
    if marker.get("frame", ref["frame"]) != ref["frame"] or not _yaw_pose(marker.get("entrance_pose")):
        return dict(result, state="unavailable")
    # Camera-derived markers keep the actual observation source in their evidence.
    destination = {k:v for k,v in candidates[0].items() if k != "state"}
    if not destination["source_kind"] and marker.get("observations"):
        destination["source_kind"] = marker["observations"][0].get("source_kind")
    return dict(result, **destination, state="resolved", entrance_pose=marker["entrance_pose"])


def _observation(item, frame):
    if not (isinstance(item, dict) and item.get("frame") == frame and identity(item.get("source_id"), 200)
            and identity(item.get("label"), 64) and identity(item.get("source_kind"), 64)
            and isinstance(item.get("evidence_ref"), str) and DIGEST.fullmatch(item["evidence_ref"])
            and finite(item.get("stamp_s")) and item["stamp_s"] > 0
            and finite(item.get("confidence")) and 0 <= item["confidence"] <= 1
            and xy(item.get("point")) and _yaw_pose(item.get("pose")) and math.dist(item["point"], item["pose"][:2]) <= 12):
        return False
    if "aliases" in item:
        aliases = item["aliases"]
        if not isinstance(aliases, list) or len(aliases) > 16 or not all(identity(a, 64) for a in aliases):
            return False
    if "environment" in item and item["environment"] not in ("indoor", "outdoor", "transition"):
        return False
    if "zone" in item and not identity(item["zone"], 64):
        return False
    if "zone_label" in item and not identity(item["zone_label"], 96):
        return False
    if "category" in item and not identity(item["category"], 64):
        return False
    if "ocr_text" in item and item["ocr_text"] is not None and not identity(item["ocr_text"], 64):
        return False
    if "building" in item and item["building"] is not None and not identity(item["building"], 64):
        return False
    if "floor" in item and item["floor"] is not None and not identity(item["floor"], 32):
        return False
    if "attributes" in item:
        attrs = item["attributes"]
        if not isinstance(attrs, list) or len(attrs) > 16 or not all(identity(a, 64) for a in attrs):
            return False
    return True


def assess_semantics(body):
    grid = Grid(body["grid"])
    map_id, frame, source = body["map_id"], body["frame"], body["observations"]
    radius = body.get("footprint_radius", .28)
    pose, bounds = body.get("pose"), body.get("bounds")
    multi_instance = bool(body.get("multi_instance", False))
    zones = body.get("zones") if isinstance(body.get("zones"), list) else []
    max_obs = MAX_SCENE_ENTITIES * 4 if multi_instance else 128
    if (not identity(map_id) or frame != grid.frame or not isinstance(source, list) or len(source) > max_obs
            or not all(_observation(item, frame) for item in source)
            or not finite(radius) or not 0 <= radius <= 5
            or pose is not None and not xy(pose)):
        raise ValueError("invalid_semantic_observations")
    if bounds is not None and (not isinstance(bounds, list) or len(bounds) != 4 or not all(finite(v) for v in bounds)
                               or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
        raise ValueError("invalid_semantic_bounds")
    safe, _ = clearance_mask(grid, radius)
    groups = {}
    seen = set()
    rejected_dynamic = []
    for item in sorted(source, key=lambda o: (o["stamp_s"], o["source_id"], o["evidence_ref"])):
        signature = (item["source_id"], item["evidence_ref"], item["label"], tuple(item["point"]))
        if signature in seen:
            continue
        seen.add(signature)
        if multi_instance and (is_dynamic_transient(item.get("category")) or is_dynamic_transient(item["label"])):
            rejected_dynamic.append({
                "label": item["label"],
                "category": canonical_category(item.get("category") or item["label"]),
                "point": item["point"],
                "stamp_s": item["stamp_s"],
                "reason": "dynamic_transient_forbidden_in_global_map",
            })
            continue
        label = _norm(item["label"])
        clusters = groups.setdefault(label, [])
        cluster = next((group for group in clusters if math.dist(group[0]["point"], item["point"]) <= .45), None)
        if cluster is None:
            clusters.append([item])
        else:
            cluster.append(item)
    candidates = []
    for name, clusters in groups.items():
        for group in clusters:
            anchor = [median(o["point"][axis] for o in group) for axis in range(2)]
            first = group[0]
            cat = canonical_category(first.get("category") or first["label"])
            ocr_text = next((o["ocr_text"] for o in group if o.get("ocr_text")), None)
            if multi_instance:
                entity_id = stable_entity_id(map_id, cat or name, anchor, ocr_text)
            else:
                seed = "/".join((map_id, name, *(str(round(v/.5)) for v in first["point"])))
                entity_id = "poi-" + hashlib.sha256(seed.encode()).hexdigest()[:16]
            entrance = _entrance(grid, safe, anchor, pose, group, bounds, radius)
            verified = _multiple_views(group)
            if multi_instance:
                reason = ("need_alternate_view" if not verified
                          else "no_verified_entrance" if entrance is None else "multi_view_and_reachable")
            else:
                reason = ("ambiguous_location" if len(clusters) != 1 else "need_alternate_view" if not verified
                          else "no_verified_entrance" if entrance is None else "multi_view_and_reachable")
            aliases = sorted({a for o in group for a in o.get("aliases", []) if a != first["label"]})
            cand = {"entity_id":entity_id,"name":first["label"],"anchor":anchor,
                    "entrance_pose":entrance,"state":"confirmed" if reason == "multi_view_and_reachable" else "proposed",
                    "reason":reason,"observations":group}
            if first.get("source_kind"):
                cand["source_kind"] = first["source_kind"]
            if first.get("evidence_ref"):
                cand["evidence_ref"] = first["evidence_ref"]
            if aliases:
                cand["aliases"] = aliases[:16]
            for opt_key in ("environment", "zone", "zone_label", "building", "floor", "ocr_text"):
                opt_val = next((o[opt_key] for o in group if o.get(opt_key) is not None), None)
                if opt_val is not None:
                    cand[opt_key] = normalize_floor(opt_val) if opt_key == "floor" and normalize_floor(opt_val) else opt_val
            if multi_instance:
                cand["category"] = cat or "landmark"
                cand["fungible"] = is_fungible_category(cat)
                attrs = sorted({a for o in group for a in o.get("attributes", [])})
                if attrs:
                    cand["attributes"] = attrs[:16]
                if zones and not cand.get("zone"):
                    z_obj = assign_zone_for_point(anchor, zones, floor=cand.get("floor"))
                    if z_obj is not None:
                        cand["zone"] = z_obj.get("zone_id") or z_obj.get("id")
                        cand.setdefault("zone_label", z_obj.get("name") or z_obj.get("label"))
                        if z_obj.get("floor") and not cand.get("floor"):
                            cand["floor"] = normalize_floor(z_obj.get("floor")) or z_obj.get("floor")
                        if z_obj.get("building") and not cand.get("building"):
                            cand["building"] = z_obj.get("building")
                        if z_obj.get("environment") and not cand.get("environment"):
                            cand["environment"] = z_obj.get("environment")
            candidates.append(cand)
    out = {"status":"ok","map_id":map_id,"frame":frame,"candidates":candidates}
    if multi_instance:
        out["rejected_dynamic"] = rejected_dynamic
        out["scene_graph"] = build_scene_graph_from_markers(
            {"id": map_id, "frame": frame},
            candidates,
            zones=zones,
            walk_graph=body.get("walk_graph") if isinstance(body.get("walk_graph"), dict) else None,
        )
    return out


def assess_scene_graph(body):
    """Build a multi-instance HierarchicalSceneGraph from multi-view static observations (SDD-079)."""
    enriched = dict(body)
    enriched["multi_instance"] = True
    return assess_semantics(enriched)


def resolve_place_scene(body):
    """Resolve natural-language or structured queries over a large multi-instance scene graph (SDD-079)."""
    query = body["query"]
    ref = body["map_ref"]
    if (not isinstance(ref, dict) or not identity(ref.get("id"))
            or not identity(ref.get("frame")) or not isinstance(ref.get("revision"), str)
            or not DIGEST.fullmatch(ref["revision"]) or ref.get("digest") != ref["revision"]):
        raise ValueError("invalid_place_query")
    if isinstance(body.get("scene_graph"), dict):
        sg = {**body["scene_graph"], "map_ref": ref}
    else:
        markers = body.get("semantic")
        if not isinstance(markers, list) or len(markers) > MAX_SCENE_ENTITIES:
            raise ValueError("invalid_place_query")
        sg = build_scene_graph_from_markers(
            ref,
            markers,
            zones=body.get("zones") if isinstance(body.get("zones"), list) else None,
            walk_graph=body.get("walk_graph") if isinstance(body.get("walk_graph"), dict) else None,
        )
    return resolve_scene_query(
        sg,
        query,
        walk_graph=body.get("walk_graph") if isinstance(body.get("walk_graph"), dict) else None,
        robot_pose=body.get("robot_pose"),
        unavailable_entity_ids=body.get("unavailable_entity_ids"),
        max_disambiguation=int(body.get("max_disambiguation", 8)),
    )


def _multiple_views(group):
    for j, first in enumerate(group):
        if first["confidence"] < .75:
            continue
        for second in group[j+1:]:
            if (second["confidence"] >= .75 and second["evidence_ref"] != first["evidence_ref"]
                    and (not first.get("image_sha256") or first["image_sha256"] != second.get("image_sha256"))
                    and second["stamp_s"]-first["stamp_s"] >= .12
                    and math.dist(first["pose"][:2], second["pose"][:2]) >= .18
                    and math.dist(first["point"], second["point"]) <= .30):
                return True
    return False


def is_evidenced_marker(item, grid):
    """Recheck that a published auto-mark has registered evidence and a free stop cell."""
    observations = item.get("observations")
    if (not isinstance(observations, list) or not 2 <= len(observations) <= 128
            or not all(_observation(x, grid.frame) and _norm(x["label"]) == _norm(item["name"])
                       and math.dist(x["point"], item["anchor"]) <= .55 for x in observations)):
        return False
    cell = grid.index(item["entrance_pose"][:2])
    return cell >= 0 and grid.cells[cell] == 0 and _multiple_views(sorted(observations, key=lambda x:x["stamp_s"]))


def _entrance(grid, safe, anchor, pose, observations, bounds, radius):
    if pose is None:
        return None
    start = grid.index(pose)
    if start < 0 or not safe[start]:
        return None

    def permitted(point):
        if bounds is None:
            return True
        x0, y0, x1, y1 = bounds
        return x0+radius <= point[0] <= x1-radius and y0+radius <= point[1] <= y1-radius

    if not permitted(pose):
        return None
    # Each measured observer pose determines the side of an actual wall. Set a
    # prospective stop on that side rather than targeting the measured sign itself.
    goals = []
    for o in observations:
        ox, oy = o["pose"][:2]
        length = math.dist([ox, oy], anchor)
        if not .42 <= length <= 8:
            continue
        for stand_off in (max(radius+.3, .75), max(radius+.5, .95), max(radius+.7, 1.15), length):
            index = grid.index([anchor[0]+(ox-anchor[0])*stand_off/length, anchor[1]+(oy-anchor[1])*stand_off/length])
            if index < 0 or not safe[index]:
                continue
            point = grid.center(index)
            if permitted(point) and math.dist(point, anchor) >= max(radius+.18, .5) and index not in goals:
                goals.append(index)
    if not goals:
        return None
    nearest = set(goals)
    seen = {start}
    available = set()
    queue = deque([start])
    while queue and nearest:
        index = queue.popleft()
        if index in nearest:
            available.add(index)
            nearest.remove(index)
        for candidate in grid.neighbors(index):
            if candidate not in seen and safe[candidate] and permitted(grid.center(candidate)):
                seen.add(candidate)
                queue.append(candidate)
    first = next((i for i in goals if i in available), None)
    if first is None:
        return None
    x, y = grid.center(first)
    return [x, y, math.atan2(anchor[1]-y, anchor[0]-x)]
