"""Import campus geometry, full-campus walkway graphs, and high-resolution corridor subgrids."""
import argparse
from collections import OrderedDict
import hashlib
import json
import math
import struct
import time
from pathlib import Path

from edge_contracts.occupancy import Grid, clearance_mask, finite
from edge_contracts.semantic_costmap import LOCOMOTION_PROFILES, validate_semantic_layers
from exploration.survey_providers import Handler, MapStore, PreviewHTTP, indexed_signature
from exploration.survey_semantic import identity
from exploration.site_config import site_config

MAP_ID = "campus-teaching-survey"
CONFIG = Path("/teaching-navigation.json")
LAYOUT = Path("/campus/layout.json")


def _build_corridor_subgrid(*, bounds, corridor_bounds, base_bounds, corridors, obstacles, frame,
                            locomotion_profile="lingao_wheeled", source_ref=None):
    ax0, ay0, ax1, ay1 = bounds
    cx0, cy0, cx1, cy1 = corridor_bounds
    x0 = max(ax0, min(cx0, cx1))
    y0 = max(ay0, min(cy0, cy1))
    x1 = min(ax1, max(cx0, cx1))
    y1 = min(ay1, max(cy0, cy1))
    if x1 - x0 < 1.2 or y1 - y0 < 1.2:
        raise ValueError("corridor_bounds_too_small")
    near_doorway = x0 < 14.0 and x1 > -6.0 and y0 < 6.0 and y1 > -16.0
    res = 0.10 if near_doorway else 0.15
    gx0 = math.floor(x0 / res) * res
    gy0 = math.floor(y0 / res) * res
    gx1 = math.ceil(x1 / res) * res
    gy1 = math.ceil(y1 / res) * res
    width = max(8, round((gx1 - gx0) / res))
    height = max(8, round((gy1 - gy0) / res))
    while width * height > 28800:
        res = round(res + 0.05, 2)
        gx0 = math.floor(x0 / res) * res
        gy0 = math.floor(y0 / res) * res
        gx1 = math.ceil(x1 / res) * res
        gy1 = math.ceil(y1 / res) * res
        width = max(8, round((gx1 - gx0) / res))
        height = max(8, round((gy1 - gy0) / res))

    from campus_walk_grid import SURFACE_SEMANTICS, occupied, walk_surface

    packed_res = struct.unpack("f", struct.pack("f", res))[0]
    cells, risk, trav, pref, step = [], [], [], [], []
    vocab = {}
    for iy in range(height):
        py = gy0 + (iy + 0.5) * packed_res
        in_base_y = base_bounds[1] <= py <= base_bounds[3]
        for ix in range(width):
            px = gx0 + (ix + 0.5) * packed_res
            in_area = ax0 <= px <= ax1 and ay0 <= py <= ay1
            in_base = in_base_y and base_bounds[0] <= px <= base_bounds[2]
            surf = walk_surface(px, py, corridors) if in_area else None
            known = in_area and (in_base or surf is not None)
            blk = occupied(px, py, obstacles, packed_res) if known else False
            val = 100 if blk else (0 if known else -1)
            cells.append(val)
            if blk:
                risk.append(1.0)
                trav.append(0.0)
                pref.append(0.0)
                step.append(0.0)
            elif not known:
                risk.append(0.34)
                trav.append(0.65)
                pref.append(0.35)
                step.append(0.80)
            elif in_base and surf is None:
                in_door = 1.50 <= px <= 2.60 and abs(py) <= 1.15
                tag = "doorway_transition" if in_door else "indoor_corridor"
                spec = ({"risk": 0.16, "traversable": 0.94, "preferred": 0.80, "steppable": 1.00}
                        if in_door else {"risk": 0.05, "traversable": 0.98, "preferred": 0.90, "steppable": 1.00})
                vocab[tag] = spec
                risk.append(spec["risk"])
                trav.append(spec["traversable"])
                pref.append(spec["preferred"])
                step.append(spec["steppable"])
            else:
                sname = surf or "paved"
                tag = {
                    "paved": "paved_walkway",
                    "gravel": "gravel_trail",
                    "survey_footpath": "street_footpath",
                }.get(sname, "paved_walkway")
                spec = dict(SURFACE_SEMANTICS.get(sname, SURFACE_SEMANTICS["paved"]))
                vocab[tag] = spec
                risk.append(spec["risk"])
                trav.append(spec["traversable"])
                pref.append(spec["preferred"])
                step.append(spec["steppable"])

    grid = dict(width=width, height=height, resolution=packed_res,
                origin=[round(gx0, 4), round(gy0, 4), 0.0], frame=frame, cells=cells)
    stamp_ns = max(1, int(time.time() * 1_000_000_000))
    if source_ref is None:
        source_ref = hashlib.sha256(
            json.dumps([grid["origin"], width, height, packed_res, locomotion_profile], separators=(",", ":")).encode()
        ).hexdigest()
    loc_id = locomotion_profile if locomotion_profile in LOCOMOTION_PROFILES else "lingao_wheeled"
    prof = LOCOMOTION_PROFILES[loc_id]
    layers = {
        "stamp_ns": stamp_ns,
        "valid_until_ns": stamp_ns + 7_200_000_000_000,
        "source_ref": source_ref,
        "locomotion_profile": loc_id,
        "min_steppable": prof["min_steppable"],
        "steppable_weight": prof["steppable_weight"],
        "vocabulary": vocab or {"paved_walkway": dict(SURFACE_SEMANTICS["paved"])},
        "risk": risk,
        "traversable": trav,
        "preferred": pref,
        "steppable": step,
    }
    validate_semantic_layers(layers, len(cells), now_ns=stamp_ns)
    return grid, layers


def site_markers(config, layout, grid, *, local_clearance_fn=None):
    zones = {z["id"]: z for z in layout["zones"]}
    nodes = {n["id"]: n for n in layout["nodes"]}
    safe, _ = clearance_mask(grid, config["radius"])
    markers = []
    for item in config["annotations"]:
        if "layout_node" in item:
            node = nodes[item["layout_node"]]
            zone = zones[node["zone"]]
            pose = [*node["xy"], 0.]
            aliases = [*item["aliases"], node["label"], *node.get("aliases", [])]
            source = "simulation_layout_node"
        else:
            zone = zones[item["zone"]]
            pose = item["entrance_pose"]
            aliases = item["aliases"]
            source = "simulation_site_annotation"
        if not all(identity(a, 120) for a in [item["name"], item["entity_id"], *aliases]):
            raise ValueError("invalid_campus_place_label")
        x, y, _ = pose
        index = grid.index([x, y])
        for bounds in (zone["bounds"], config["area"]["bounds"]):
            x0, y0, x1, y1 = bounds
            if not x0 < x < x1 or not y0 < y < y1:
                raise ValueError("stop position outside registered area")
        if local_clearance_fn is not None:
            if index < 0 or not local_clearance_fn(x, y):
                raise ValueError(f"imported stop position inside excluded footprint: {item['entity_id']}")
        elif index < 0 or not safe[index]:
            raise ValueError("imported stop position inside excluded footprint")
        markers.append(dict(**{k: item[k] for k in ("entity_id", "name")},
                            aliases=sorted(set(aliases) - {item["name"]}), entrance_pose=pose, anchor=[x, y],
                            frame=grid.frame, environment=zone["kind"], zone=zone["id"], zone_label=zone["label"],
                            state="confirmed", source_kind=source))
    if not markers or len({m["entity_id"] for m in markers}) != len(markers):
        raise ValueError("campus requires unique semantic entity IDs")
    return markers


def _build_walk_graph(layout_dir, layout, site, nodes):
    manifest = json.loads((layout_dir / "overview/manifest.json").read_bytes())
    route, = (r for r in manifest["routes"] if r["id"] == site["walk"]["route_id"])
    allowed_surfaces = set(site["walk"].get("surfaces") or ["paved"])
    graph_nodes = {}
    node_labels = dict(site.get("node_labels") or {})
    for n in layout["nodes"]:
        graph_nodes[n["id"]] = [float(n["xy"][0]), float(n["xy"][1])]
        node_labels.setdefault(n["id"], n["label"])
    graph_nodes["teaching_north_wait"] = [3.30, 0.85]
    node_labels.setdefault("teaching_north_wait", "教学楼门外北侧等候点")
    for nid, xy_val in nodes.items():
        graph_nodes[nid] = [float(xy_val[0]), float(xy_val[1])]
    for marker in site.get("annotations") or []:
        wn = marker.get("walk_node")
        if wn and marker.get("name"):
            node_labels[wn] = marker["name"]
    edges = [
        {"from": "teaching_lobby", "to": "teaching_door", "surface": "paved", "width_m": 2.2,
         "length_m": round(math.dist(graph_nodes["teaching_lobby"], graph_nodes["teaching_door"]), 3)},
        {"from": "teaching_door", "to": "teaching_exit", "surface": "paved", "width_m": 2.2,
         "length_m": round(math.dist(graph_nodes["teaching_door"], graph_nodes["teaching_exit"]), 3)},
        {"from": "teaching_exit", "to": "teaching_north_wait", "surface": "paved", "width_m": 2.6,
         "length_m": round(math.dist(graph_nodes["teaching_exit"], graph_nodes["teaching_north_wait"]), 3)},
    ]
    if site["walk"].get("all_edges"):
        raw_edges = list(route["edges"])
    else:
        selected = site["walk"]["nodes"]
        by_pair = {(e["from"], e["to"]): e for e in route["edges"]}
        raw_edges = [by_pair[a, b] for a, b in zip(selected, selected[1:])]
    for e in raw_edges:
        if e["surface"] not in allowed_surfaces:
            continue
        u, v = e["from"], e["to"]
        edges.append({
            "from": u,
            "to": v,
            "surface": e["surface"],
            "width_m": float(e["width_m"]),
            "length_m": round(math.dist(graph_nodes[u], graph_nodes[v]), 3),
        })
    for link_pair in site["walk"].get("extra_links") or []:
        u, v = link_pair["from"], link_pair["to"]
        surf = link_pair["surface"]
        if surf not in allowed_surfaces:
            continue
        edges.append({
            "from": u,
            "to": v,
            "surface": surf,
            "width_m": float(link_pair["width_m"]),
            "length_m": round(math.dist(graph_nodes[u], graph_nodes[v]), 3),
        })
    return {
        "nodes": graph_nodes,
        "node_labels": node_labels,
        "edges": edges,
        "structures": list(site.get("structures") or []),
        "bidirectional": True,
    }


def publication(config=None, *, _return_runtime=False):
    config = config or json.loads(CONFIG.read_bytes())
    layout = json.loads(LAYOUT.read_bytes())
    if layout["id"] != "campus_large" or layout["frame"] != "odom":
        raise ValueError("campus layout identity mismatch")
    floor_objects = [f for f in layout["features"] if f["base_z"] < .6]
    bounds = config["area"]["bounds"]
    site = config.get("site")
    width = height = 120
    resolution, origin = .1, [-6., -6.]
    corridor_graph_mode = bool(site and site.get("corridor_graph"))
    runtime_ctx = None
    if site:
        from campus_walk_grid import SURFACE_SEMANTICS, on_walk, occupied, paved_edges, static_obstacles, walk_surface
        base_bounds = json.loads(CONFIG.read_bytes())["area"]["bounds"]
        nodes, corridors, world = paved_edges(LAYOUT.parent, site, layout["revision"])
        obstacles = static_obstacles(world, bounds)
        width = int(site["grid"].get("width", site["grid"]["cells"]))
        height = int(site["grid"].get("height", site["grid"]["cells"]))
        resolution, origin = site["grid"]["resolution_m"], site["grid"]["origin"]
        layout["zones"].append(site["zone"])
        config = dict(config, annotations=[*config["annotations"], *[
            dict(marker, entrance_pose=[*nodes[marker["walk_node"]], 0.], zone=site["zone"]["id"])
            for marker in site["annotations"]]])
        if corridor_graph_mode:
            runtime_ctx = {
                "bounds": bounds,
                "base_bounds": base_bounds,
                "corridors": corridors,
                "obstacles": obstacles,
                "frame": layout["frame"],
                "radius": config["radius"],
                "locomotion_profile": site.get("locomotion_profile", "lingao_wheeled"),
                "walk_graph": _build_walk_graph(LAYOUT.parent, layout, site, nodes),
            }
    packed_res = struct.unpack("f", struct.pack("f", resolution))[0]
    cells = []
    ov_risk, ov_trav, ov_pref, ov_step = [], [], [], []
    for y in range(height):
        for x in range(width):
            px, py = (x + .5) * packed_res + origin[0], (y + .5) * packed_res + origin[1]
            known = bounds[0] <= px <= bounds[2] and bounds[1] <= py <= bounds[3]
            if site:
                in_base = base_bounds[0] <= px <= base_bounds[2] and base_bounds[1] <= py <= base_bounds[3]
                surf = walk_surface(px, py, corridors) if known else None
                if corridor_graph_mode and not surf and not in_base and packed_res >= 0.5:
                    for dx, dy in ((-0.35 * packed_res, 0.0), (0.35 * packed_res, 0.0),
                                   (0.0, -0.35 * packed_res), (0.0, 0.35 * packed_res)):
                        surf = walk_surface(px + dx, py + dy, corridors)
                        if surf is not None:
                            break
                known = known and (in_base or surf is not None)
                blocked = occupied(px, py, obstacles, min(packed_res, 0.15)) if known else False
                if corridor_graph_mode:
                    if blocked:
                        ov_risk.append(1.0); ov_trav.append(0.0); ov_pref.append(0.0); ov_step.append(0.0)
                    elif not known:
                        ov_risk.append(0.34); ov_trav.append(0.65); ov_pref.append(0.35); ov_step.append(0.80)
                    elif in_base and surf is None:
                        ov_risk.append(0.06); ov_trav.append(0.98); ov_pref.append(0.90); ov_step.append(1.00)
                    else:
                        sp = SURFACE_SEMANTICS.get(surf or "paved", SURFACE_SEMANTICS["paved"])
                        ov_risk.append(sp["risk"]); ov_trav.append(sp["traversable"])
                        ov_pref.append(sp["preferred"]); ov_step.append(sp["steppable"])
            else:
                blocked = any(abs(px - f["xy"][0]) <= (f["size"][0] + .1) / 2 and
                              abs(py - f["xy"][1]) <= (f["size"][1] + .1) / 2 for f in floor_objects)
            cells.append(100 if blocked else 0 if known else -1)

    grid = dict(width=width, height=height, resolution=packed_res,
                origin=[*origin, 0.], frame=layout["frame"], cells=cells)
    grid_obj = Grid(grid)
    local_check = None
    if corridor_graph_mode and runtime_ctx is not None:
        def local_check(mx, my):
            sub_g, _ = _build_corridor_subgrid(
                bounds=bounds, corridor_bounds=[mx - 2.2, my - 2.2, mx + 2.2, my + 2.2],
                base_bounds=base_bounds, corridors=corridors, obstacles=obstacles, frame=layout["frame"],
                locomotion_profile=runtime_ctx["locomotion_profile"],
            )
            sg = Grid(sub_g)
            idx = sg.index([mx, my])
            if idx < 0 or not clearance_mask(sg, config["radius"])[0][idx]:
                return False
            ov_idx = grid_obj.index([mx, my])
            if ov_idx >= 0 and grid["cells"][ov_idx] != 0:
                grid["cells"][ov_idx] = 0
                ov_risk[ov_idx], ov_trav[ov_idx], ov_pref[ov_idx], ov_step[ov_idx] = 0.06, 0.98, 0.90, 1.0
            return True

    markers = site_markers(config, layout, Grid(grid), local_clearance_fn=local_check)
    if corridor_graph_mode and runtime_ctx is not None and local_check is not None:
        for nid, nxy in (runtime_ctx["walk_graph"].get("nodes") or {}).items():
            if not local_check(nxy[0], nxy[1]):
                raise ValueError(f"topological walk node inside excluded footprint: {nid}")
    map_id = config["navigation_map_id"]
    meta = dict(map_id=map_id, scene_revision=layout["revision"],
                layout_sha256=hashlib.sha256(LAYOUT.read_bytes()).hexdigest(),
                world_sha256=hashlib.sha256(Path("/campus/world.sdf").read_bytes()).hexdigest(),
                source="campus_large.layout", annotation_source=CONFIG.name)
    if site:
        meta.update(route_source="campus_large.overview.manifest", site_sha256=indexed_signature(site))
        if "nodes" in site["walk"]:
            meta["walk_nodes"] = site["walk"]["nodes"]
        if corridor_graph_mode and runtime_ctx is not None:
            meta["walk_graph"] = runtime_ctx["walk_graph"]
            meta["structures"] = list(runtime_ctx["walk_graph"].get("structures") or [])
            meta["corridor_graph"] = True
            meta["locomotion_profile"] = runtime_ctx["locomotion_profile"]
        if "enu_origin" in site:
            meta["enu_origin"] = list(site["enu_origin"])
    revision = indexed_signature([grid, markers, meta])
    map_ref = dict(id=map_id, frame="odom", digest=revision, revision=revision)
    scene = dict(map_ref=map_ref, frame=layout["frame"], source=meta["source"], features=layout["features"],
                 zones=layout["zones"])
    result = dict(status="ok", map_ref=map_ref, scene_geometry=scene, grid=grid, semantic=markers, manifest=meta, avoid=[])
    if corridor_graph_mode:
        loc_id = runtime_ctx["locomotion_profile"]
        prof = LOCOMOTION_PROFILES.get(loc_id, LOCOMOTION_PROFILES["lingao_wheeled"])
        stamp_ns = 1_700_000_000_000_000_000
        result["semantic_layers"] = {
            "stamp_ns": stamp_ns,
            "valid_until_ns": stamp_ns + 86_400_000_000_000,
            "source_ref": revision,
            "locomotion_profile": loc_id,
            "min_steppable": prof["min_steppable"],
            "steppable_weight": prof["steppable_weight"],
            "vocabulary": {
                "indoor_corridor": {"risk": 0.06, "traversable": 0.98, "preferred": 0.90, "steppable": 1.00},
                "paved_walkway": dict(SURFACE_SEMANTICS["paved"]),
                "gravel_trail": dict(SURFACE_SEMANTICS["gravel"]),
                "street_footpath": dict(SURFACE_SEMANTICS["survey_footpath"]),
            },
            "risk": ov_risk,
            "traversable": ov_trav,
            "preferred": ov_pref,
            "steppable": ov_step,
        }
    if _return_runtime:
        return result, runtime_ctx
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("serve", "seed"))
    args = parser.parse_args()
    config = site_config(CONFIG)
    data, runtime_ctx = publication(config, _return_runtime=True)
    map_id = data["map_ref"]["id"]
    if args.command == "serve":
        surveys = MapStore("/var/lib/edge-survey-maps")
        imports = {map_id: data}
        runtimes = {map_id: runtime_ctx} if runtime_ctx is not None else {}
        corridor_cache = OrderedDict()
        if map_id != MAP_ID:
            imports[MAP_ID] = publication()

        def publish(body):
            if body.get("map_id") in imports:
                raise ValueError("imported_map_id_reserved")
            return surveys.publish(body)

        def load(body):
            req_id = body.get("map_id")
            if req_id not in imports:
                return surveys.load(body)
            pub = imports[req_id]
            if body.get("revision") not in (None, pub["map_ref"]["revision"]):
                raise LookupError("map_not_found")
            cbounds = body.get("corridor_bounds")
            ctx = runtimes.get(req_id)
            now_ns = max(1, int(time.time() * 1_000_000_000))
            if cbounds is None or ctx is None:
                if "semantic_layers" in pub:
                    return {
                        **pub,
                        "semantic_layers": {
                            **pub["semantic_layers"],
                            "stamp_ns": now_ns,
                            "valid_until_ns": now_ns + 7_200_000_000_000,
                        },
                    }
                return pub
            if (not isinstance(cbounds, list) or len(cbounds) != 4
                    or not all(finite(v) for v in cbounds)):
                raise ValueError("invalid_corridor_bounds")
            loc_prof = body.get("locomotion_profile") or ctx["locomotion_profile"]
            if loc_prof not in LOCOMOTION_PROFILES:
                raise ValueError("invalid_locomotion_profile")
            rounded = tuple(round(float(v), 2) for v in cbounds)
            cache_key = (req_id, pub["map_ref"]["revision"], rounded, loc_prof)
            if cache_key in corridor_cache:
                corridor_cache.move_to_end(cache_key)
                sub_grid, base_layers = corridor_cache[cache_key]
            else:
                sub_grid, base_layers = _build_corridor_subgrid(
                    bounds=ctx["bounds"],
                    corridor_bounds=list(rounded),
                    base_bounds=ctx["base_bounds"],
                    corridors=ctx["corridors"],
                    obstacles=ctx["obstacles"],
                    frame=ctx["frame"],
                    locomotion_profile=loc_prof,
                    source_ref=pub["map_ref"]["revision"],
                )
                corridor_cache[cache_key] = (sub_grid, base_layers)
                while len(corridor_cache) > 64:
                    corridor_cache.popitem(last=False)
            fresh_layers = {**base_layers, "stamp_ns": now_ns, "valid_until_ns": now_ns + 7_200_000_000_000}
            return {
                "status": "ok",
                "map_ref": pub["map_ref"],
                "corridor_grid": sub_grid,
                "corridor_semantic_layers": fresh_layers,
            }

        with PreviewHTTP(("0.0.0.0", 8138), {"/load": load, "/publish": publish}, Handler) as server:
            server.serve_forever()
    else:
        from exploration.ros_sim import checkpoint
        path = Path("/session/sessions.json")
        rows = json.loads(path.read_bytes()) if path.is_file() else {}
        if map_id in rows and rows[map_id].get("map_ref") != data["map_ref"]:
            raise ValueError("existing site session belongs to a different map")
        if map_id not in rows:
            grid = data["grid"]
            known = sum(c >= 0 for c in grid["cells"])
            rows[map_id] = dict(
                id=map_id, kind="map_import", text=config["area"]["aliases"][0] + "底图与地点标注",
                status="SUCCEEDED", phase="MAP_PUBLISHED", events=[], map_ref=data["map_ref"],
                area=config["area"]["bounds"], grid=grid,
                coverage=dict(known=known, total=len(grid["cells"]), unknown=len(grid["cells"]) - known),
                markers=[dict(x=m["entrance_pose"][0], y=m["entrance_pose"][1], label=m["name"],
                              status=m["state"], entity_id=m["entity_id"],
                              entrance=m["entrance_pose"], environment=m.get("environment"),
                              zone_label=m.get("zone_label"), aliases=m.get("aliases", [])) for m in data["semantic"]],
                evidence=data["manifest"],
            )
            if "semantic_layers" in data:
                rows[map_id]["semantic_layers"] = data["semantic_layers"]
        rows[map_id]["scene_geometry"] = data["scene_geometry"]
        checkpoint(path, rows)
        print(json.dumps(data["map_ref"]))


if __name__ == "__main__":
    main()
