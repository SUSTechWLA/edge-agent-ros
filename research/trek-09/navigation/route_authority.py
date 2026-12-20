"""SDD-102. Revision-bound route receipts in an isolated software controller.

No ROS publishers or motion clients. A commit to the controller journal is the
observable software acceptance. The caller owns independent stop/arrival observations.
"""
from contextlib import contextmanager
import json
import math
import sqlite3

from edge_contracts.navigation import NavigationError, digest, identifier, map_reference, position
from edge_contracts.occupancy import Grid, clearance_mask
from navigation.grid_corridor import segment_admitted
from navigation.planner import plan_route


VERSION = "1.1.0"
ENDPOINT_TOLERANCE_M = 0.12


class PlannerFailure(Exception):
    """Explicit backend outcome from an injected planner; details are kept in the receipt."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _endpoint_check(path, start, target):
    """Retain measured discrepancies. Never substitute a requested coordinate into the path."""
    if not isinstance(path, (tuple, list)) or not path:
        return "candidate_empty", {}
    try:
        points = [_xy(p) for p in path]
    except (TypeError, ValueError):
        return "candidate_invalid_coordinates", {}
    errors = {"start_m": math.dist(points[0], start), "target_m": math.dist(points[-1], target),
              "raw_start_xy": points[0], "raw_end_xy": points[-1], "tolerance_m": ENDPOINT_TOLERANCE_M}
    if errors["start_m"] > ENDPOINT_TOLERANCE_M:
        return "candidate_start_mismatch", errors
    if errors["target_m"] > ENDPOINT_TOLERANCE_M:
        return "candidate_target_mismatch", errors
    return None, errors


def _id(value):
    if not identifier(value):
        raise ValueError("invalid_identifier")
    return value


def _xy(value):
    return position(list(value), 2)


class RouteAuthority:
    """One isolated robot, one durable database, one SQLite connection per worker."""

    def __init__(self, db_path, *, planner_fn=None):
        self._planner_fn = planner_fn
        self.db = sqlite3.connect(db_path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS maps(
                revision TEXT PRIMARY KEY, digest TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS active_map(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision TEXT NOT NULL, epoch INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS operations(
                id TEXT PRIMARY KEY, parent TEXT UNIQUE, depth INTEGER NOT NULL, budget INTEGER NOT NULL,
                state TEXT NOT NULL, reason TEXT, binding TEXT NOT NULL, accept_count INTEGER NOT NULL DEFAULT 0,
                witness TEXT UNIQUE, observations TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS one_robot_motion ON operations((1))
                WHERE state IN ('ACCEPTED','STOP_REQUIRED');
        """)
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(operations)")}
        if "observations" not in columns:
            self.db.execute("ALTER TABLE operations ADD COLUMN observations TEXT")

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def _transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def publish_map(self, revision, grid, targets):
        """Activate one immutable grid plus its independently registered entity coordinates."""
        _id(revision)
        Grid(grid)
        if not isinstance(targets, dict):
            raise ValueError("invalid_targets")
        payload = {"grid": grid, "targets": {_id(k): _xy(v) for k, v in targets.items()}}
        encoded = json.dumps(payload, allow_nan=False, sort_keys=True)
        identity = digest(payload)
        with self._transaction():
            old = self.db.execute("SELECT digest FROM maps WHERE revision=?", (revision,)).fetchone()
            if old is not None and old["digest"] != identity:
                raise ValueError("immutable_revision_conflict")
            self.db.execute("INSERT OR IGNORE INTO maps VALUES(?,?,?)", (revision, identity, encoded))
            active = self.db.execute("SELECT * FROM active_map").fetchone()
            if active and active["revision"] == revision:
                return {"revision": revision, "epoch": active["epoch"], "map_digest": identity}
            epoch = active["epoch"] + 1 if active else 1
            self.db.execute("INSERT OR REPLACE INTO active_map VALUES(1,?,?)", (revision, epoch))
            self.db.execute("UPDATE operations SET state='STOP_REQUIRED',reason='map_changed' WHERE state='ACCEPTED'")
        return {"revision": revision, "epoch": epoch, "map_digest": identity}

    def preview(self, target_id, start_xy, *, radius=0.30):
        """Read-only planning path shared by all experiment arms, with no writes to the ledger."""
        _id(target_id)
        start = _xy(start_xy)
        if type(radius) not in (int, float) or not 0 < radius <= 2.0:
            raise ValueError("invalid_radius")
        snapshot = self.db.execute("""
            SELECT revision,epoch,digest,payload FROM active_map JOIN maps USING(revision)
        """).fetchone()
        if snapshot is None:
            raise ValueError("map_unavailable")
        publication = json.loads(snapshot["payload"])
        target = publication["targets"].get(target_id)
        grid_data = publication["grid"]
        path = []
        route_ref = None
        diagnostics = {}
        endpoint = {}
        reason = "unknown_target"
        if target is not None:
            grid = Grid(grid_data)
            if self._planner_fn is not None:
                try:
                    path, route_ref = self._planner_fn(
                        grid_data=json.loads(snapshot["payload"])["grid"], start_xy=list(start),
                        target_xy=list(target), radius=float(radius),
                        revision=snapshot["revision"], epoch=int(snapshot["epoch"]), map_digest=snapshot["digest"])
                    reason = "planner_empty_unclassified"
                except PlannerFailure as exc:
                    reason, diagnostics = exc.code, exc.detail or {}
                except (ConnectionError, TimeoutError) as exc:
                    reason, diagnostics = "planner_unavailable", {"error_type": type(exc).__name__}
            else:
                record = {"site_id": "software", "map_id": "site", "revision": snapshot["revision"],
                          "frame_id": grid.frame, "kind": "occupancy", "geometry": grid_data}
                profile = {"dimensions": 2, "clearance_m": radius, "route_type": "ground", "algorithm_ref": "astar"}
                catalog = {"actors": {"robot": {"profile_ref": "ground", "map_key": "site"}},
                           "profiles": {"ground": profile}, "maps": {"site": record},
                           "destinations": {target_id: [{"map_key": "site", "profiles": ["ground"], "position_m": target}]}}
                localization = {"actor_ref": "robot", "map_ref": map_reference(record), "frame_id": grid.frame,
                                "localization_epoch": str(snapshot["epoch"]), "clock_id": "software-epoch",
                                "stamp_ns": snapshot["epoch"], "position_m": start}
                try:
                    candidate = plan_route(catalog, "robot", target_id, localization)
                    path = candidate["waypoints"]
                    route_ref = candidate["route_ref"]
                except NavigationError as exc:
                    reason = "no_route" if exc.code == "navigation.unreachable" else exc.code
            if path:
                reason, endpoint = _endpoint_check(path, start, target)
                if not reason:
                    clear, _ = clearance_mask(grid, radius)
                    route_points = [start, *path, target]
                    if not all(segment_admitted(a, b, grid, clear.__getitem__)
                               for a, b in zip(route_points, route_points[1:])):
                        reason = "candidate_clearance_rejected"
                if reason:
                    path = []
        binding = dict(revision=snapshot["revision"], epoch=snapshot["epoch"],
                       map_digest=snapshot["digest"], target_id=target_id, target_xy=target,
                       start_xy=start, radius=float(radius), path=path, planner_route_ref=route_ref)
        return {**binding, "binding_digest": digest(binding), "state": "READY" if path else "REJECTED",
                "reason": reason, "endpoint_check": endpoint, "planner_diagnostics": diagnostics}

    def _get(self, operation_id):
        return self.db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()

    def get(self, operation_id):
        op = self._get(_id(operation_id))
        if not op:
            raise ValueError("unknown_operation")
        return {**json.loads(op["binding"]), "operation_id": op["id"], "parent_id": op["parent"],
                "state": op["state"], "reason": op["reason"], "accept_count": op["accept_count"],
                "depth": op["depth"], "max_rebinds": op["budget"], "witness_id": op["witness"],
                "observations": json.loads(op["observations"]) if op["observations"] else []}

    def _store(self, operation_id, receipt, *, parent, depth, budget):
        self.db.execute("""
            INSERT INTO operations(id,parent,depth,budget,state,reason,binding) VALUES(?,?,?,?,?,?,?)
        """, (operation_id, parent, depth, budget, receipt["state"], receipt["reason"],
              json.dumps(receipt, allow_nan=False)))
        return self.get(operation_id)

    def preflight(self, operation_id, target_id, start_xy, *, radius=0.30, max_rebinds=1):
        _id(operation_id)
        _id(target_id)
        if operation_id.startswith("rebind-"):
            raise ValueError("reserved_child_operation_id")
        start = _xy(start_xy)
        if type(max_rebinds) is not int or not 0 <= max_rebinds <= 16:
            raise ValueError("invalid_rebind_budget")
        with self._transaction():
            if self._get(operation_id):
                old = self.get(operation_id)
                if (old["parent_id"] is not None or old["target_id"] != target_id or old["start_xy"] != start
                        or old["radius"] != radius or old["max_rebinds"] != max_rebinds):
                    raise ValueError("operation_payload_conflict")
                return old
            receipt = self.preview(target_id, start, radius=radius)
            return self._store(operation_id, receipt, parent=None, depth=0, budget=max_rebinds)

    def accept(self, operation_id):
        """Software-side CAS and acceptance effect share a single controller transaction."""
        with self._transaction():
            op = self.get(operation_id)
            if op["state"] != "READY":
                return op
            active = self.db.execute("SELECT revision,epoch FROM active_map").fetchone()
            if (active["revision"], active["epoch"]) != (op["revision"], op["epoch"]):
                self.db.execute("UPDATE operations SET state='REJECTED',reason='stale_binding' WHERE id=?",
                                (operation_id,))
            else:
                endpoint_error, _ = _endpoint_check(op["path"], op["start_xy"], op["target_xy"])
                if endpoint_error:
                    self.db.execute("UPDATE operations SET state='REJECTED',reason=? WHERE id=?",
                                    (endpoint_error, operation_id))
                    return self.get(operation_id)
                busy = self.db.execute("""
                    SELECT id FROM operations WHERE state IN ('ACCEPTED','STOP_REQUIRED')
                """).fetchone()
                if busy:
                    raise ValueError("controller_busy")
                self.db.execute("UPDATE operations SET state='ACCEPTED',accept_count=1 WHERE id=?", (operation_id,))
            return self.get(operation_id)

    def _witness(self, operation_id, witness_id, samples, from_state, to_state):
        _id(witness_id)
        with self._transaction():
            op = self.get(operation_id)
            if op["state"] == to_state and op["witness_id"] == witness_id:
                return op
            if op["state"] != from_state:
                raise ValueError("witness_state_mismatch")
            if self.db.execute("SELECT 1 FROM operations WHERE witness=?", (witness_id,)).fetchone():
                raise ValueError("witness_already_used")
            if not isinstance(samples, (list, tuple)) or len(samples) != 3:
                raise ValueError("three_stationary_observations_required")
            observations = []
            last_ns = 0
            for sample in samples:
                if not isinstance(sample, dict):
                    raise ValueError("invalid_witness_sample")
                stamp, speed = sample.get("stamp_ns"), sample.get("speed_mps")
                if (type(stamp) is not int or stamp <= last_ns or type(speed) not in (int, float)
                        or not math.isfinite(speed) or abs(speed) > 0.02):
                    raise ValueError("witness_not_stationary")
                point = _xy(sample["xy"])
                if to_state == "COMPLETED" and math.dist(point, op["target_xy"]) > 0.12:
                    raise ValueError("arrival_outside_bound_target")
                observations.append({"stamp_ns": stamp, "speed_mps": speed, "xy": point})
                last_ns = stamp
            self.db.execute("UPDATE operations SET state=?,reason=NULL,witness=?,observations=? WHERE id=?",
                            (to_state, witness_id, json.dumps(observations), operation_id))
            return self.get(operation_id)

    def confirm_stopped(self, operation_id, witness_id, *, samples=None):
        return self._witness(operation_id, witness_id, samples, "STOP_REQUIRED", "STOPPED")

    def complete(self, operation_id, witness_id, *, samples=None):
        return self._witness(operation_id, witness_id, samples, "ACCEPTED", "COMPLETED")

    def rebind(self, parent_id, start_xy):
        """Plan the original entity again from the caller's observed stopped position."""
        start = _xy(start_xy)
        with self._transaction():
            parent = self.get(parent_id)
            child = self.db.execute("SELECT id FROM operations WHERE parent=?", (parent_id,)).fetchone()
            if child:
                existing = self.get(child["id"])
                if existing["start_xy"] != start:
                    raise ValueError("operation_payload_conflict")
                return existing
            preaccept_stale = parent["state"] == "REJECTED" and parent["reason"] == "stale_binding"
            if parent["state"] != "STOPPED" and not preaccept_stale:
                raise ValueError("parent_not_settled")
            if parent["depth"] >= parent["max_rebinds"]:
                raise ValueError("rebind_budget_exhausted")
            if parent["state"] == "STOPPED" and (
                    not parent["observations"] or math.dist(parent["observations"][-1]["xy"], start) > 0.12):
                raise ValueError("rebind_start_outside_stop_witness")
            receipt = self.preview(parent["target_id"], start, radius=parent["radius"])
            child_id = "rebind-" + digest([parent_id, "next"])[7:]
            return self._store(child_id, receipt, parent=parent_id, depth=parent["depth"] + 1,
                               budget=parent["max_rebinds"])
