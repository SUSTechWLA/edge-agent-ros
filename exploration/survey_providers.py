"""DSH providers for measured exploration, semantics, routes, and map publication."""

import argparse
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock
import time

from edge_contracts.hd_map_tiles import extract_corridor_subgrid
from edge_contracts.occupancy import Grid, _json, finite, grid_cells_bytes, pack_grid_wire, save_map
from edge_contracts.preview_http import PreviewHTTP, json_reply
from edge_contracts.scene_graph import MAX_SCENE_ENTITIES, is_dynamic_transient
from edge_contracts.semantic_costmap import LOCOMOTION_PROFILES
from edge_contracts.semantic_scene import compact_scene
from exploration.corridor_review import review_corridor
from exploration.survey_route import route
from exploration.survey_semantic import assess_semantics, identity, is_evidenced_marker, resolve_place, resolve_place_scene
from exploration.survey_strategy import frontier, validate_avoid_regions, xy
from navigation.topological_patrol import plan_topological_patrol


MAP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}")
REVISION = re.compile(r"[0-9a-f]{64}")
REQUEST_LIMIT = 8_000_000
ROLES = {"frontier": ("/frontier",), "semantic": ("/semantic", "/resolve", "/scene-query"),
         "maps": ("/publish", "/load", "/scene"), "route": ("/route",), "corridor": ("/corridor-review",),
         "topology": ("/topological-patrol",)}
ROLES["readonly"] = tuple(path for role in ("frontier", "semantic", "route", "corridor", "topology") for path in ROLES[role])


def match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def indexed_signature(value):
    return hashlib.sha256(_json(value)).hexdigest()


def candidate_valid(item):
    if (not isinstance(item, dict) or not identity(item.get("entity_id"))
            or not identity(item.get("name"), 64) or not xy(item.get("anchor"))
            or item.get("state") not in ("proposed", "confirmed")):
        return False
    pose = item.get("entrance_pose")
    return ((pose is None and item["state"] == "proposed")
            or (isinstance(pose, list) and len(pose) == 3 and all(finite(v) for v in pose)))


class MapStore:
    """Index only durable artifacts. An operation ID cannot change an admitted payload."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / "map-catalog.sqlite"
        self._tiles_cache = OrderedDict()
        self._corridor_cache = OrderedDict()
        with self.open() as db:
            db.execute("CREATE TABLE IF NOT EXISTS maps (operation TEXT PRIMARY KEY, "
                       "map_id TEXT NOT NULL, revision TEXT NOT NULL, frame TEXT NOT NULL, "
                       "UNIQUE (map_id, revision))")

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.database, timeout=2)
        try:
            with db:
                yield db
        finally:
            db.close()

    def publish(self, body):
        map_id, operation = body["map_id"], body["operation_id"]
        raw_grid, semantic = body["grid"], body["semantic"]
        if (not match(MAP_ID, map_id) or not identity(operation, 240) or not isinstance(semantic, list)
                or len(semantic) > MAX_SCENE_ENTITIES or not all(candidate_valid(row) for row in semantic)
                or len({row["entity_id"] for row in semantic}) != len(semantic)):
            raise ValueError("invalid_map_publication")
        if any(is_dynamic_transient(row.get("category")) or is_dynamic_transient(row.get("name")) for row in semantic):
            raise ValueError("dynamic_transient_forbidden_in_global_map")
        grid = Grid(raw_grid)
        if any(item["state"] == "confirmed" and not is_evidenced_marker(item, grid) for item in semantic):
            raise ValueError("confirmed_marker_evidence_invalid")
        data = dict(frame=grid.frame, origin=[grid.ox, grid.oy, grid.yaw], width=grid.width,
                    height=grid.height, resolution=grid.resolution, cells=list(grid.cells))
        metadata = {key: body[key] for key in
                    ("operation_id", "robot_id", "calibration_id", "stamp_ns", "state", "reason")}
        if any(not identity(metadata[key], 240) for key in ("robot_id", "calibration_id", "state", "reason")):
            raise ValueError("invalid_map_provenance")
        metadata.update(map_id=map_id, semantic=semantic)
        if "source_scan_ref" in body:
            ref = body["source_scan_ref"]
            if (not isinstance(ref,dict) or set(ref) != {"id","revision","frame"} or
                    not match(MAP_ID,ref["id"]) or not match(REVISION,ref["revision"]) or ref["frame"] != grid.frame):
                raise ValueError("invalid_map_scan_source")
            metadata["source_scan_ref"] = ref
        if "survey_provenance" in body:
            source = body["survey_provenance"]
            if (not isinstance(source, dict) or set(source) != {"frame", "epoch_ns", "source_node", "map_source",
                    "pose_source", "start", "farthest", "end", "track_sha256"} or source["frame"] != grid.frame or
                    type(source["epoch_ns"]) is not int or source["epoch_ns"] <= 0 or
                    not all(identity(source[k], 200) for k in ("source_node", "map_source", "pose_source")) or
                    not match(REVISION, source["track_sha256"]) or
                    not all(isinstance(source[k], list) and len(source[k]) == 3 and type(source[k][0]) is int
                            and source[k][0] >= source["epoch_ns"] and all(finite(v) for v in source[k][1:])
                            for k in ("start", "farthest", "end")) or
                    not source["start"][0] <= source["farthest"][0] <= source["end"][0]):
                raise ValueError("invalid_floor_survey_provenance")
            metadata["survey_provenance"] = source
        if "avoid" in body:
            metadata["avoid"] = validate_avoid_regions(body["avoid"])

        # Optional geo-anchored FAST-LIVO2 + GNSS HD map extensions (backward-compatible)
        companion_blobs = {}
        if "enu_origin" in body:
            eo = body["enu_origin"]
            if not (isinstance(eo, list) and len(eo) == 3 and all(finite(v) for v in eo)):
                raise ValueError("invalid_enu_origin")
            metadata["enu_origin"] = [float(v) for v in eo]
        if "bounds" in body:
            b = body["bounds"]
            if not (isinstance(b, list) and len(b) == 4 and all(finite(v) for v in b) and b[0] < b[2] and b[1] < b[3]):
                raise ValueError("invalid_map_bounds")
            metadata["bounds"] = [float(v) for v in b]
        if body.get("corridor_graph") is True:
            metadata["corridor_graph"] = True
        if isinstance(body.get("walk_graph"), dict):
            metadata["walk_graph"] = body["walk_graph"]
        if isinstance(body.get("structures"), list):
            metadata["structures"] = body["structures"]
        if isinstance(body.get("indoor_reloc_anchors"), list):
            metadata["indoor_reloc_anchors"] = body["indoor_reloc_anchors"]
        if isinstance(body.get("rectification_summary"), dict):
            metadata["rectification_summary"] = body["rectification_summary"]
        for comp_key, fname in (
            ("hd_tiles", "hd_tiles.json"),
            ("semantic_layers", "semantic_layers.json"),
            ("indoor_reloc_grid", "indoor_reloc_grid.json"),
            ("scene_graph", "scene_graph.json"),
        ):
            if isinstance(body.get(comp_key), dict):
                raw_bytes = _json(body[comp_key])
                companion_blobs[fname] = raw_bytes
                metadata.setdefault("companion_sha256", {})[fname] = hashlib.sha256(raw_bytes).hexdigest()

        revision = indexed_signature([data, metadata])
        ref = {"id": map_id, "revision": revision, "frame": grid.frame, "digest": revision}
        target_dir = self.directory / map_id / revision
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT map_id, revision FROM maps WHERE operation=?", (operation,)).fetchone()
            if existing is not None and existing != (map_id, revision):
                raise ValueError("map_operation_conflict")
            manifest = save_map(target_dir, data, metadata=metadata)
            for fname, raw_bytes in companion_blobs.items():
                (target_dir / fname).write_bytes(raw_bytes)
            if existing is None:
                db.execute("INSERT INTO maps VALUES (?, ?, ?, ?)", (operation, map_id, revision, grid.frame))
        return {"status": "ok", "map_ref": ref, "manifest": manifest}

    def scene(self, body):
        """Read a bounded set of semantic entities from one verified, immutable map."""
        if set(body) - {"map_id", "revision", "query", "limit"} or not match(REVISION, body.get("revision")):
            raise ValueError("scene_revision_required")
        limit, query = body.get("limit", 4), body.get("query", "")
        if type(limit) != int or not 1 <= limit <= 6 or not isinstance(query, str) or len(query) > 96:
            raise ValueError("invalid_scene_query")
        loaded = self.load({"map_id": body["map_id"], "revision": body["revision"]})
        ref = loaded["map_ref"]
        query = query.strip().casefold()
        rows = []
        for row in loaded["semantic"]:
            names = [row["entity_id"], row["name"], *row.get("aliases", [])]
            if not query or any(query == str(name).casefold() for name in names):
                rows.append(row)
        nodes, edges = [], []
        for row in sorted(rows, key=lambda row: row["entity_id"])[:limit]:
            node = dict(id=row["entity_id"], label=row["name"], kind="place",
                        state=row["state"], position_m=row["anchor"])
            nodes.append(node)
            if row.get("entrance_pose") is not None:
                x, y, yaw = row["entrance_pose"]
                approach = "approach." + indexed_signature(row["entity_id"])[:20]
                nodes.append(dict(id=approach, label=row["name"], kind="viewpoint",
                                  state=row["state"], position_m=[x, y], yaw_rad=yaw))
                edges.append([approach, "approach_to", node["id"]])
        return compact_scene(dict(version=1, scope="map_revision", source_ref=ref["revision"],
                                  frame=ref["frame"], map_ref=ref, nodes=nodes, edges=edges,
                                  stamp_ns=str(loaded["manifest"]["metadata"]["stamp_ns"]),
                                  omitted=max(0, len(rows)-limit)))

    def load(self, body):
        map_id, revision = body["map_id"], body.get("revision")
        if not match(MAP_ID, map_id) or revision is not None and not match(REVISION, revision):
            raise ValueError("invalid_map_reference")
        with self.open() as db:
            if revision is None:
                rows = db.execute("SELECT revision, frame, operation FROM maps WHERE map_id=? LIMIT 2",
                                  (map_id,)).fetchall()
            else:
                rows = db.execute("SELECT revision, frame, operation FROM maps WHERE map_id=? AND revision=?",
                                  (map_id, revision)).fetchall()
        if not rows:
            raise LookupError("map_not_found")
        if len(rows) != 1:
            raise ValueError("map_revision_required")
        revision, frame, operation = rows[0]
        directory = self.directory / map_id / revision
        try:
            manifest = json.loads((directory / "manifest.json").read_bytes())
            data = (directory / "occupancy.json").read_bytes()
            metadata = manifest["metadata"]
            grid = json.loads(data)
            actual = {key: hashlib.sha256((directory / key).read_bytes()).hexdigest()
                      for key in ("occupancy.json", "map.yaml", "map.pgm")}
            comp_expected = metadata.get("companion_sha256") or {}
            comp_actual = {
                fname: hashlib.sha256((directory / fname).read_bytes()).hexdigest()
                for fname in comp_expected
            }
            valid = (actual == manifest["sha256"] and comp_actual == comp_expected
                     and metadata["map_id"] == map_id
                     and metadata["operation_id"] == operation and grid["frame"] == frame
                     and indexed_signature([grid, metadata]) == revision)
            if not valid:
                raise ValueError("map_artifact_invalid")
        except (ValueError, TypeError, OSError, KeyError) as error:
            raise ValueError("map_artifact_invalid") from error

        ref = {"id": map_id, "revision": revision, "frame": frame, "digest": revision}
        # Surface corridor/GNSS keys on manifest top-level for consumer compatibility while preserving manifest["metadata"]
        enriched_manifest = dict(manifest)
        for k in ("corridor_graph", "walk_graph", "structures", "enu_origin", "bounds", "indoor_reloc_anchors"):
            if k in metadata and k not in enriched_manifest:
                enriched_manifest[k] = metadata[k]

        cbounds = body.get("corridor_bounds")
        if cbounds is not None:
            if not isinstance(cbounds, list) or len(cbounds) != 4 or not all(finite(v) for v in cbounds):
                raise ValueError("invalid_corridor_bounds")
            loc_prof = body.get("locomotion_profile") or "lingao_wheeled"
            if loc_prof not in LOCOMOTION_PROFILES:
                raise ValueError("invalid_locomotion_profile")
            rounded = tuple(round(float(v), 2) for v in cbounds)
            cache_key = (map_id, revision, rounded, loc_prof)
            now_ns = max(1, int(time.time() * 1_000_000_000))
            if cache_key in self._corridor_cache:
                self._corridor_cache.move_to_end(cache_key)
                sub_grid, sub_layers = self._corridor_cache[cache_key]
            elif "hd_tiles.json" in comp_expected:
                t_key = (map_id, revision)
                if t_key in self._tiles_cache:
                    self._tiles_cache.move_to_end(t_key)
                    tiles_doc = self._tiles_cache[t_key]
                else:
                    tiles_doc = json.loads((directory / "hd_tiles.json").read_bytes())
                    self._tiles_cache[t_key] = tiles_doc
                    while len(self._tiles_cache) > 3:
                        self._tiles_cache.popitem(last=False)
                map_bounds = metadata.get("bounds") or tiles_doc.get("bounds")
                built = extract_corridor_subgrid(
                    tiles_doc,
                    bounds=map_bounds,
                    corridor_bounds=list(rounded),
                    locomotion_profile=loc_prof,
                    frame=frame,
                )
                sub_grid, sub_layers = built["grid"], built["semantic_layers"]
                self._corridor_cache[cache_key] = (sub_grid, sub_layers)
                while len(self._corridor_cache) > 16:
                    self._corridor_cache.popitem(last=False)
            else:
                sub_grid, sub_layers = grid, None
            want_bin = bool(body.get("binary_grid")) and os.environ.get("EDGE_DISABLE_BINARY_GRID") != "1"
            inproc = bool(body.get("_inprocess"))
            def _fmt_grid(g):
                if not want_bin or not isinstance(g, dict):
                    return g
                if inproc:
                    out_g = {k: v for k, v in g.items() if k not in ("cells", "cells_b64", "shm_grid")}
                    out_g["cells_bin"] = grid_cells_bytes(g)
                    return out_g
                return pack_grid_wire(g, use_shm=True)

            out_corridor = {"status": "ok", "map_ref": ref, "corridor_grid": _fmt_grid(sub_grid)}
            if sub_layers is not None:
                out_corridor["corridor_semantic_layers"] = {
                    **sub_layers,
                    "stamp_ns": now_ns,
                    "valid_until_ns": now_ns + 7_200_000_000_000,
                }
            if body.get("include_reloc_anchors") and "indoor_reloc_grid.json" in comp_expected:
                out_corridor["indoor_reloc_grid"] = _fmt_grid(json.loads((directory / "indoor_reloc_grid.json").read_bytes()))
                out_corridor["indoor_reloc_anchors"] = metadata.get("indoor_reloc_anchors") or []
            return out_corridor

        want_bin = bool(body.get("binary_grid")) and os.environ.get("EDGE_DISABLE_BINARY_GRID") != "1"
        inproc = bool(body.get("_inprocess"))
        def _fmt_full_grid(g):
            if not want_bin or not isinstance(g, dict):
                return g
            if inproc:
                out_g = {k: v for k, v in g.items() if k not in ("cells", "cells_b64", "shm_grid")}
                out_g["cells_bin"] = grid_cells_bytes(g)
                return out_g
            return pack_grid_wire(g, use_shm=True)

        out = {
            "status": "ok",
            "map_ref": ref,
            "manifest": enriched_manifest,
            "grid": _fmt_full_grid(grid),
            "semantic": metadata["semantic"],
            "avoid": metadata.get("avoid", []),
        }
        if "semantic_layers.json" in comp_expected:
            now_ns = max(1, int(time.time() * 1_000_000_000))
            layers = json.loads((directory / "semantic_layers.json").read_bytes())
            out["semantic_layers"] = {**layers, "stamp_ns": now_ns, "valid_until_ns": now_ns + 7_200_000_000_000}
        if "scene_graph.json" in comp_expected:
            out["scene_graph"] = json.loads((directory / "scene_graph.json").read_bytes())
        if body.get("include_reloc_anchors") and "indoor_reloc_grid.json" in comp_expected:
            out["indoor_reloc_grid"] = _fmt_full_grid(json.loads((directory / "indoor_reloc_grid.json").read_bytes()))
            out["indoor_reloc_anchors"] = metadata.get("indoor_reloc_anchors") or []
        return out


class SurveyProviderHTTP(PreviewHTTP):
    """Keep bounded execution separate from read-only health and fault inspection."""

    def __init__(self, address, endpoints, handler):
        self.limits = {"work": 8, "lookup": 2}
        self.active = {}
        self.busy_rejections = 0
        self.admission = Lock()
        super().__init__(address, endpoints, handler, connection_limit=sum(self.limits.values()) + 2)

    @staticmethod
    def lane(path):
        return "lookup" if path in ("/resolve", "/scene-query") else "work"

    def start_work(self, path):
        lane = self.lane(path)
        with self.admission:
            count = sum(n for p, n in self.active.items() if self.lane(p) == lane)
            if count >= self.limits[lane]:
                self.busy_rejections += 1
                return False
            self.active[path] = self.active.get(path, 0) + 1
            return True

    def finish_work(self, path):
        with self.admission:
            self.active[path] -= 1
            if not self.active[path]:
                del self.active[path]

    def diagnostics(self):
        with self.admission:
            return {"active_by_path": dict(self.active), "limits": dict(self.limits),
                    "busy_rejections": self.busy_rejections}


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, value):
        _, media, raw, _ = json_reply(status, value)
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            self.respond(200, {"status": "ok", "paths": sorted(self.server.node)})
        elif self.path == "/diagnostics" and isinstance(self.server, SurveyProviderHTTP):
            self.respond(200, self.server.diagnostics())
        else:
            self.respond(404, {"error": "provider_endpoint_unavailable"})

    def do_POST(self):
        handler = self.server.node.get(self.path)
        if handler is None:
            self.respond(404, {"error": "provider_endpoint_unavailable"})
            return
        if not isinstance(self.server, SurveyProviderHTTP):
            return self.execute(handler)
        if not self.server.start_work(self.path):
            return self.respond(503, {"error": "provider_busy", "retryable": True})
        try:
            return self.execute(handler)
        finally:
            self.server.finish_work(self.path)

    def execute(self, handler):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= REQUEST_LIMIT:
                self.respond(413 if length > REQUEST_LIMIT else 400, {"error": "invalid_request_size"})
                return
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("expected_object")
            result = handler(body)
        except KeyError:
            self.respond(400, {"error": "required_field_missing"})
        except LookupError as error:
            self.respond(404, {"error": str(error)})
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
            self.respond(409 if str(error) == "map_operation_conflict" else 422, {"error": str(error)})
        except (OSError, sqlite3.Error):
            logging.exception("survey provider unavailable")
            self.respond(503, {"error": "provider_unavailable"})
        else:
            self.respond(200, result)

    def log_message(self, format, *args):
        if args and len(args) > 1 and str(args[1]) != "200":
            super().log_message(format, *args)


def build_provider_endpoints(state, role="all"):
    endpoints = {"/frontier": frontier, "/semantic": assess_semantics, "/resolve": resolve_place,
                 "/scene-query": resolve_place_scene, "/route": route,
                 "/corridor-review": review_corridor, "/topological-patrol": plan_topological_patrol}
    if role in ("all", "maps"):
        maps = MapStore(state)
        endpoints.update({"/publish": maps.publish, "/load": maps.load, "/scene": maps.scene})
    if role != "all":
        endpoints = {path: endpoints[path] for path in ROLES[role]}
    return endpoints


def serve(bind, port, state, role):
    endpoints = build_provider_endpoints(state, role)
    with SurveyProviderHTTP((bind, port), endpoints, Handler) as server:
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8138)
    parser.add_argument("--state", default="/var/lib/edge-survey-maps")
    parser.add_argument("--role", choices=("all", *ROLES), default="all")
    args = parser.parse_args()
    serve(args.bind, args.port, args.state, args.role)


if __name__ == "__main__":
    main()
