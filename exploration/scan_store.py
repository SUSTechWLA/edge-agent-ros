"""User-owned scan sessions with transactional fixed-frame occupancy tiles."""
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import re
import sqlite3
import time

from edge_contracts.occupancy import Grid, finite
from edge_contracts.occupancy_windows import coordinates, fingerprint


SIZE = 64
EMPTY = bytes(SIZE * SIZE)
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
OP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}")


def packed(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


class ScanStore:
    def __init__(self, path, *, max_tiles=16384):
        self.path, self.max_tiles = path, max_tiles
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS scans (id TEXT PRIMARY KEY, state TEXT NOT NULL, meta TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_scan ON scans ((1)) WHERE state != 'SEALED';
                CREATE TABLE IF NOT EXISTS tiles (id TEXT, x INTEGER, y INTEGER, cells BLOB NOT NULL,
                    digest TEXT NOT NULL, known INTEGER NOT NULL, occupied INTEGER NOT NULL, PRIMARY KEY(id,x,y));
                CREATE TABLE IF NOT EXISTS operations (op TEXT PRIMARY KEY, request TEXT NOT NULL, receipt TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS trail (id TEXT, stamp INTEGER, x REAL, y REAL, PRIMARY KEY(id,stamp));
                CREATE TABLE IF NOT EXISTS trail_breaks (id TEXT, stamp INTEGER, PRIMARY KEY(id,stamp));
                CREATE TABLE IF NOT EXISTS pause_baselines (id TEXT PRIMARY KEY, x INTEGER, y INTEGER,
                    w INTEGER,h INTEGER,cells BLOB NOT NULL);
            """)

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.path, timeout=3)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    @staticmethod
    def head(db, scan_id):
        row = db.execute("SELECT state,meta FROM scans WHERE id=?", (scan_id,)).fetchone()
        if row is None:
            raise LookupError("scan_not_found")
        return row[0], json.loads(row[1])

    @staticmethod
    def save(db, meta, state):
        meta.update(state=state, updated_at=time.time())
        db.execute("UPDATE scans SET state=?,meta=? WHERE id=?", (state, packed(meta), meta["scan_id"]))

    def current(self):
        with self.db() as db:
            row = db.execute("SELECT meta FROM scans WHERE state!='SEALED'").fetchone()
            return json.loads(row[0]) if row else None

    def metadata(self, scan_id):
        with self.db() as db:
            return self.head(db,scan_id)[1]

    def prior_command(self, op):
        with self.db() as db:
            row = db.execute("SELECT receipt FROM operations WHERE op=?", (op,)).fetchone()
            return json.loads(row[0]) if row else None

    def motion_status(self, scan_id, status):
        with self.db(True) as db:
            state, meta = self.head(db,scan_id)
            if state != "OPEN":
                return
            if status:
                meta["motion_status"] = status
            else:
                meta.pop("motion_status",None)
            self.save(db,meta,state)

    def command(self, body):
        action, scan_id, op = (body.get(k) for k in ("action", "scan_id", "operation_id"))
        if (set(body) != {"action","scan_id","operation_id"} or not isinstance(scan_id, str) or not ID.fullmatch(scan_id)
                or not isinstance(op, str) or not OP.fullmatch(op) or action not in ("start","pause","resume","end")):
            raise ValueError("invalid_scan_command")
        with self.db(True) as db:
            prior = db.execute("SELECT request,receipt FROM operations WHERE op=?", (op,)).fetchone()
            if prior:
                if prior[0] != packed(body):
                    raise ValueError("scan_operation_conflict")
                return json.loads(prior[1])
            if action == "start":
                if db.execute("SELECT 1 FROM scans WHERE id=? OR state!='SEALED'", (scan_id,)).fetchone():
                    raise ValueError("scan_already_exists_or_active")
                meta = dict(scan_id=scan_id, revision=0, tile_size=SIZE, started_at=time.time())
                state = "STARTING"
                db.execute("INSERT INTO scans VALUES(?,?,?)", (scan_id,state,"{}"))
            else:
                state, meta = self.head(db, scan_id)
                if action == "pause" and state == "OPEN":
                    state = "PAUSED"
                    meta["pause_sequence"] = meta.get("pause_sequence",0)+1
                    meta["pause_anchor"] = meta.get("last_pose")
                elif action == "resume" and state == "PAUSED":
                    state = "OPEN"
                    meta["resume_pending"] = True
                elif action == "end" and state in ("OPEN","PAUSED","FAULT","STARTING","RESETTING"):
                    digest = sha256(packed(meta).encode())
                    for x,y,val in db.execute("SELECT x,y,digest FROM tiles WHERE id=? ORDER BY x,y",(scan_id,)):
                        digest.update(packed([x,y,val]).encode())
                    for sample in db.execute("SELECT stamp,x,y FROM trail WHERE id=? ORDER BY stamp",(scan_id,)):
                        digest.update(packed(sample).encode())
                    for sample in db.execute("SELECT stamp FROM trail_breaks WHERE id=? ORDER BY stamp",(scan_id,)):
                        digest.update(packed(sample).encode())
                    state = "SEALED"
                    meta["scan_ref"] = dict(id=scan_id, revision=digest.hexdigest(), frame=meta.get("frame"))
                else:
                    raise ValueError("scan_action_conflict")
            self.save(db, meta, state)
            receipt = dict(schema_version=1, action=action, operation_id=op, scan_id=scan_id, state=state,
                           revision=meta["revision"])
            if action == "end":
                receipt["scan_ref"] = meta["scan_ref"]
            db.execute("INSERT INTO operations VALUES(?,?,?)", (op,packed(body),packed(receipt)))
            return receipt

    def transition(self, scan_id, expected, state, **updates):
        with self.db(True) as db:
            current, meta = self.head(db,scan_id)
            if current != expected:
                return False
            meta.update(updates)
            self.save(db,meta,state)
            return True

    def integrate(self, scan_id, snap, *, markers=None):
        with self.db(True) as db:
            state, meta = self.head(db,scan_id)
            if state != "OPEN":
                return False
            grid = Grid(snap["grid"])
            if (snap.get("map_source") != meta["map_source"] or snap.get("pose_source") != meta["pose_source"]
                    or snap.get("map_epoch_ns") != int(meta["epoch_ns"]) or grid.frame != meta["frame"]
                    or snap["pose"].get("frame") != meta["frame"] or snap.get("clock_domain") != meta["clock_domain"]
                    or snap.get("map_owner") != meta["source_node"] or snap.get("pose_owner") != meta["source_node"]
                    or snap.get("map_header_ns") != snap["stamp"] or snap.get("pose_header_ns") != snap.get("pose_stamp_ns")):
                raise ValueError("scan_source_or_epoch_changed")
            stamp, pose_stamp = snap["stamp"], snap["pose_header_ns"]
            now = snap.get("ros_now_ns",0)
            if type(now) is not int or now<=0 or not all(-200_000_000 <= now-t <= 1_400_000_000 for t in (stamp,pose_stamp)):
                raise ValueError("scan_stale_sensor_clock")
            last = int(meta.get("last_grid_ns", meta["epoch_ns"]))
            if stamp < last or pose_stamp < int(meta.get("last_pose_ns",meta["epoch_ns"])):
                raise ValueError("scan_clock_rewind")
            digest = fingerprint(grid)
            if stamp == last:
                if meta.get("last_input_digest") and digest != meta["last_input_digest"]:
                    raise ValueError("scan_stamp_conflict")
                return False
            if pose_stamp <= int(meta["epoch_ns"]):
                return False
            origin = meta.setdefault("origin", list(snap["grid"]["origin"]))
            res = meta.setdefault("resolution", grid.resolution)
            if (not math.isclose(res,grid.resolution,rel_tol=1e-7) or
                    abs(math.remainder(origin[2]-grid.yaw, math.tau)) > 1e-7):
                raise ValueError("scan_lattice_changed")
            dx,dy = grid.ox-origin[0],grid.oy-origin[1]
            ix,iy = coordinates((dx*grid.c+dy*grid.s)/res,(-dx*grid.s+dy*grid.c)/res)
            if meta.get("resume_pending"):
                db.execute("INSERT OR REPLACE INTO pause_baselines VALUES(?,?,?,?,?,?)",
                           (scan_id,ix,iy,grid.width,grid.height,bytes(v+1 for v in grid.cells)))
            base = db.execute("SELECT x,y,w,h,cells FROM pause_baselines WHERE id=?",(scan_id,)).fetchone()
            mask = bytearray(base[4]) if base else None
            mask_changed = False
            changed = {}
            for i,v in enumerate(grid.cells):
                if v < 0:
                    continue
                y,x = divmod(i,grid.width)
                if base:
                    bx,by=ix+x-base[0],iy+y-base[1]
                    if 0 <= bx < base[2] and 0 <= by < base[3]:
                        at = by*base[2]+bx
                        if mask[at] == v+1:
                            continue
                        if mask[at] != 255:
                            mask[at] = 255
                            mask_changed = True
                tx,cx = divmod(ix+x,SIZE)
                ty,cy = divmod(iy+y,SIZE)
                key = tx,ty
                if key not in changed:
                    tile = db.execute("SELECT cells FROM tiles WHERE id=? AND x=? AND y=?", (scan_id,tx,ty)).fetchone()
                    changed[key] = bytearray(tile[0] if tile else EMPTY)
                changed[key][cy*SIZE+cx] = v+1
            if mask_changed:
                db.execute("UPDATE pause_baselines SET cells=? WHERE id=?",(mask,scan_id))
            for (tx,ty),cells in changed.items():
                known = len(cells)-cells.count(0)
                occupied = sum(c >= 51 for c in cells)
                db.execute("INSERT OR REPLACE INTO tiles VALUES(?,?,?,?,?,?,?)",
                           (scan_id,tx,ty,cells,sha256(cells).hexdigest(),known,occupied))
            count, x0,y0,x1,y1 = db.execute("SELECT count(*),min(x),min(y),max(x),max(y) FROM tiles WHERE id=?",(scan_id,)).fetchone()
            if count > self.max_tiles:
                raise ValueError("scan_tile_capacity")
            if count:
                meta["bounds_cells"] = [x0*SIZE,y0*SIZE,(x1+1)*SIZE,(y1+1)*SIZE]
            meta.update(revision=meta["revision"]+1,last_grid_ns=str(stamp),last_pose_ns=str(pose_stamp),
                        last_input_digest=digest,tile_count=count)
            if markers is not None:
                meta["markers"] = markers
            pose = snap["pose"]
            if not all(finite(pose.get(k)) for k in ("x","y","yaw")):
                raise ValueError("scan_invalid_pose")
            meta["last_pose"] = {**pose,"stamp_ns":str(pose_stamp)}
            stop = meta.get("motion_status")
            if stop and (abs(pose.get("speed",0)) > .02 or abs(pose.get("yaw_rate",0)) > .04
                         or math.dist((pose["x"],pose["y"]),stop["xy"]) > .02):
                meta.pop("motion_status",None)
            prior = db.execute("SELECT x,y FROM trail WHERE id=? ORDER BY stamp DESC LIMIT 1",(scan_id,)).fetchone()
            if meta.get("resume_pending"):
                db.execute("INSERT OR IGNORE INTO trail_breaks VALUES(?,?)",(scan_id,pose_stamp))
            if prior is None or meta.get("resume_pending") or math.dist(prior,(pose["x"],pose["y"])) >= .025:
                db.execute("INSERT OR IGNORE INTO trail VALUES(?,?,?,?)",(scan_id,pose_stamp,pose["x"],pose["y"]))
            meta.pop("resume_pending",None)
            self.save(db,meta,state)
            return True

    def read(self, scan_id=None, *, tile=None, overview=False):
        with self.db() as db:
            if scan_id is None:
                rows = [json.loads(r[0]) for r in db.execute("SELECT meta FROM scans ORDER BY rowid DESC")]
                names = ("scan_id","state","frame","epoch_ns","revision","updated_at","scan_ref")
                return dict(schema_version=1,active_scan_id=next((m["scan_id"] for m in rows if m["state"]!="SEALED"),None),
                            sessions=[{k:m[k] for k in names if k in m} for m in rows])
            _,meta = self.head(db,scan_id)
            revision = meta["revision"]
            source = {k:meta[k] for k in ("frame","epoch_ns","map_source","pose_source","source_node","clock_domain") if k in meta}
            if tile is not None:
                tx,ty = tile
                row = db.execute("SELECT cells,digest FROM tiles WHERE id=? AND x=? AND y=?", (scan_id,tx,ty)).fetchone()
                if row is None:
                    raise LookupError("scan_tile_not_observed")
                x,y,a = meta["origin"]
                r = meta["resolution"]
                dx,dy = tx*SIZE*r,ty*SIZE*r
                grid = dict(frame=meta["frame"],width=SIZE,height=SIZE,resolution=r,
                            origin=[x+dx*math.cos(a)-dy*math.sin(a),y+dx*math.sin(a)+dy*math.cos(a),a],
                            cells=[v-1 for v in row[0]])
                return dict(schema_version=1,scan_id=scan_id,revision=revision,tile_x=tx,tile_y=ty,grid=grid,
                            tile_digest=row[1], **source)
            if overview:
                b = meta.get("bounds_cells",[0,0,0,0])
                stride = max(1, math.ceil(max(b[2]-b[0],b[3]-b[1])/(63*SIZE)))
                bins = {}
                for x,y,known,occupied in db.execute("SELECT x,y,known,occupied FROM tiles WHERE id=?",(scan_id,)):
                    pair = bins.setdefault((x//stride,y//stride),[0,0])
                    pair[0] += known
                    pair[1] += occupied
                return dict(schema_version=1,scan_id=scan_id,revision=revision,tile_stride=stride,
                            bins=[[*key,*val] for key,val in sorted(bins.items())], **source)
            count = db.execute("SELECT count(*) FROM trail WHERE id=?",(scan_id,)).fetchone()[0]
            step = max(1, math.ceil(max(0,count-1)/511))
            meta["measured_trail"] = [[str(t),x,y] for i,(t,x,y) in enumerate(
                db.execute("SELECT stamp,x,y FROM trail WHERE id=? ORDER BY stamp",(scan_id,)))
                if i%step == 0 or i == count-1]
            meta["trail_breaks_ns"] = [str(r[0]) for r in db.execute(
                "SELECT stamp FROM trail_breaks WHERE id=? ORDER BY stamp", (scan_id,))]
            return dict(schema_version=1,session=meta)

    def navigation_window(self, scan_id, template):
        """Load only the mission's authorized navigation window from a sealed scan."""
        g = Grid(template)
        with self.db() as db:
            state, meta = self.head(db,scan_id)
            if state != "SEALED" or meta.get("frame") != g.frame or not meta.get("origin"):
                raise ValueError("sealed_scan_window_unavailable")
            x,y,a = meta["origin"]
            if not math.isclose(g.resolution,meta["resolution"],rel_tol=1e-7) or abs(math.remainder(a-g.yaw,math.tau))>1e-7:
                raise ValueError("sealed_scan_lattice_changed")
            dx,dy = g.ox-x,g.oy-y
            ix,iy = coordinates((dx*g.c+dy*g.s)/g.resolution,(-dx*g.s+dy*g.c)/g.resolution)
            cells = [-1] * (g.width*g.height)
            for tx,ty,raw in db.execute("SELECT x,y,cells FROM tiles WHERE id=? AND x BETWEEN ? AND ? AND y BETWEEN ? AND ?",
                    (scan_id,ix//SIZE,(ix+g.width-1)//SIZE,iy//SIZE,(iy+g.height-1)//SIZE)):
                left, top = tx*SIZE-ix, ty*SIZE-iy
                for yy in range(max(top,0),min(g.height,top+SIZE)):
                    for xx in range(max(left,0),min(g.width,left+SIZE)):
                        cells[yy*g.width+xx] = raw[(yy-top)*SIZE+xx-left]-1
            clean_template = {k: v for k, v in template.items() if k not in ("cells_bin", "cells_b64", "shm_grid")}
            return {**clean_template, "cells": cells}, meta["scan_ref"]
