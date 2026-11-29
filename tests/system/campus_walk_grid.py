"""Rasterize only the selected paved campus edges and their near-ground collision shapes."""
import json
import math
from xml.etree import ElementTree as ET


SURFACE_SEMANTICS = {
    "paved": {"risk": 0.06, "traversable": 0.98, "preferred": 0.88, "steppable": 1.00},
    "survey_footpath": {"risk": 0.10, "traversable": 0.95, "preferred": 0.82, "steppable": 0.96},
    "gravel": {"risk": 0.28, "traversable": 0.82, "preferred": 0.44, "steppable": 0.74},
}


def paved_edges(root, site, revision):
    manifest = json.loads((root/"overview/manifest.json").read_bytes())
    if manifest["scene_revision"] != revision or manifest["frame"] != "odom":
        raise ValueError("walk manifest does not match the indoor scene")
    route, = (r for r in manifest["routes"] if r["id"] == site["walk"]["route_id"])
    nodes = {n["id"]: n["xy"] for n in route["nodes"]}
    edges_by_pair = {(e["from"], e["to"]): e for e in route["edges"]}
    world = ET.parse(root/"world.sdf").getroot().find("world")
    allowed_surfaces = set(site["walk"].get("surfaces") or ["paved"])
    if site["walk"].get("all_edges"):
        chosen_edges = list(route["edges"])
    elif "edges" in site["walk"]:
        chosen_edges = [edges_by_pair[tuple(pair)] for pair in site["walk"]["edges"]]
    else:
        selected = site["walk"]["nodes"]
        chosen_edges = [edges_by_pair[start, end] for start, end in zip(selected, selected[1:])]
    corridors = []
    for edge in chosen_edges:
        model = world.find(f"model[@name='{edge['model']}']")
        if edge["surface"] not in allowed_surfaces or model.find(f".//visual[@name='{edge['visual']}']") is None:
            raise ValueError("physical walkway missing from world")
        corridors.append((nodes[edge["from"]], nodes[edge["to"]], edge["width_m"]/2, edge["surface"]))
    for extra_id, extra_xy in (site["walk"].get("extra_nodes") or {}).items():
        nodes[extra_id] = [float(extra_xy[0]), float(extra_xy[1])]
    for link_pair in site["walk"].get("extra_links") or []:
        a_id, b_id, width_m, surface = link_pair["from"], link_pair["to"], float(link_pair["width_m"]), link_pair["surface"]
        if surface not in allowed_surfaces:
            raise ValueError("extra walkway surface not allowed")
        corridors.append((nodes[a_id], nodes[b_id], width_m / 2.0, surface))
    return nodes, corridors, world


def on_walk(x, y, corridors):
    return walk_surface(x, y, corridors) is not None


def walk_surface(x, y, corridors):
    best_surface = None
    best_pref = -1.0
    for item in corridors:
        ax, ay = item[0]
        bx, by = item[1]
        radius = item[2]
        surface = item[3] if len(item) > 3 else "paved"
        dx, dy = bx-ax, by-ay
        denom = dx*dx + dy*dy
        t = min(1., max(0., ((x-ax)*dx+(y-ay)*dy)/denom)) if denom > 1e-12 else 0.0
        if math.hypot(x-ax-t*dx, y-ay-t*dy) <= radius:
            pref = SURFACE_SEMANTICS.get(surface, SURFACE_SEMANTICS["paved"])["preferred"]
            if pref > best_pref:
                best_pref = pref
                best_surface = surface
    return best_surface


def static_obstacles(world, bounds):
    obstacles = []
    for model in world.findall("model"):
        if model.get("name") not in ("teaching", "road"):
            continue
        if any(float(v) for v in model.findtext("pose", "0").split()):
            raise ValueError("campus collision frame changed")
        for link in model.findall("link"):
            if any(float(v) for v in link.findtext("pose", "0").split()):
                raise ValueError("campus link frame changed")
            for part in link.findall("collision"):
                x,y,z,roll,pitch,yaw = map(float,part.findtext("pose","0 0 0 0 0 0").split())
                geometry = part.find("geometry")
                size = geometry.findtext("box/size")
                radius = geometry.findtext("cylinder/radius")
                if size:
                    w,d,h = map(float,size.split())
                elif radius:
                    w=d=2*float(radius)
                    h=float(geometry.findtext("cylinder/length"))
                else:
                    continue
                reach = math.hypot(w,d)/2+.1
                if (x+reach<bounds[0] or y+reach<bounds[1] or x-reach>bounds[2] or y-reach>bounds[3]
                        or z-h/2>.6 or z+h/2<.1):
                    continue
                if roll or pitch:
                    raise ValueError("inclined near-ground campus collision needs rasterizer support")
                obstacles.append((x,y,math.cos(yaw),math.sin(yaw),w/2,d/2,bool(radius)))
    return obstacles


def occupied(x, y, obstacles, cell):
    padding=cell*math.sqrt(.5)
    for ox,oy,c,s,hw,hd,circular in obstacles:
        dx,dy=x-ox,y-oy
        if circular:
            if math.hypot(dx,dy) <= hw+padding:
                return True
        elif abs(c*dx+s*dy)<=hw+padding and abs(-s*dx+c*dy)<=hd+padding:
            return True
    return False
