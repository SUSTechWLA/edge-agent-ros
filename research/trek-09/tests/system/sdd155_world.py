"""SDD-155. Known-map 10 cm mission fixture; no ROS, model, or physical command path."""
from collections import deque
from copy import deepcopy
import hashlib
import json

from tests.system.sdd155_extract import FIXTURE

SCHEMA = "sdd155.world.1.0.0"
FINGERPRINT = "7293f7804bc61c8736b70e791af20102fe45c41ec1e4bd28b9cf60fff409c214"
STATIONS = ("前台", "仓库", "实验室", "车间", "充电桩")
DOCK = STATIONS[-1]
MAX_OPERATIONS = 256


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _require(ok, code):
    if not ok:
        raise ValueError(code)


class Floor:
    """Immutable geometry shared by the simulator and independent scorer."""

    def __init__(self, scene):
        data = json.loads(FIXTURE.read_bytes())
        _require(_digest(data) == FINGERPRINT, "fixture_mismatch")
        _require(scene in data["scenes"], "unknown_scene")
        part = data["scenes"][scene]
        self.scene, self.building = scene, part["building"]
        self.grid = part["grid"]
        self.dock = tuple(part["dock"])
        dx, self.threshold = (40, 80) if scene == "atrium" else (45, 115)
        self.targets = dict(zip(STATIONS, ((80, 30), (140, 50), (80-dx, self.threshold),
                                           (80+dx, self.threshold), self.dock)))
        self.capacity, self.initial = (600, 240) if scene == "recharge" else (4000, 4000)
        self.reserve = self.capacity // 10
        _require(all(self.clear(p, "open") for p in self.targets.values()), "bad_entrance")

    def clear(self, point, barrier):
        x, y = point
        if not (0 <= x < 161 and 0 <= y < 146) or self.grid[y][x] == "#":
            return False
        # Only doorway goals are legal. Do not cut through private room interiors.
        if y > self.threshold or (x > 140 and 35 <= y <= 65):
            return False
        return y != 55 or barrier == "open" or (barrier == "partial" and abs(x-80) > 65)

    def label(self, point):
        return next((name for name, p in self.targets.items() if p == point), None)


def _path(floor, start, goal, barrier):
    """Deterministic four-connected shortest path on a bounded, known floor."""
    frontier, parent = deque([start]), {start: None}
    while frontier:
        x, y = p = frontier.popleft()
        if p == goal:
            path = []
            while p is not None:
                path.append(p)
                p = parent[p]
            return path[::-1]
        for q in ((x, y+1), (x+1, y), (x-1, y), (x, y-1)):
            if q not in parent and floor.clear(q, barrier):
                parent[q] = p
                frontier.append(q)
    return None


def _rooms(floor):
    return {name: dict(id=f"{floor.building}-{n}", name=name, occupied=occupied, open=True, revision=1)
            for n, (name, occupied) in enumerate(zip(STATIONS, (False, False, True, None, False)), 1)}


class IndoorWorld:
    """Single-owner simulated navigation tool. Use a fresh instance per trial."""

    names = STATIONS

    def __init__(self, scene="atrium", *, on_step=None):
        self._on_step = on_step
        self._floor = floor = Floor(scene)
        self._state = dict(schema=SCHEMA, fixture=FINGERPRINT, scene=scene, position=list(floor.dock),
                           energy=floor.initial, records=[], rooms=_rooms(floor), barrier="open", edits={})

    def sense(self):
        s, f = self._state, self._floor
        place = f.label(tuple(s["position"]))
        return dict(place=place, soc=s["energy"]/f.capacity,
                    observed=[deepcopy(s["rooms"][place])] if place else [])

    def update_room(self, name, *, occupied, opened):
        _require(name in self.names and type(opened) is bool and
                 (occupied is None or type(occupied) is bool), "invalid_occupancy")
        room = self._state["rooms"][name]
        room.update(occupied=occupied, open=opened, revision=room["revision"]+1)

    def set_corridor(self, opened):
        _require(type(opened) is bool, "invalid_barrier")
        s = self._state
        records = s["records"]
        # Even slots are boundaries between operations. Odd slots are at-dock checkpoints.
        slot = 2*len(records) - int(bool(records) and records[-1]["status"] == "WAITING")
        s["edits"][str(slot)] = s["barrier"] = "open" if opened else "closed"

    def checkpoint(self):
        return dict(deepcopy(self._state), sha256=_digest(self._state))

    @classmethod
    def restore(cls, checkpoint):
        state = deepcopy(checkpoint)
        digest = state.pop("sha256", None)
        _require(digest == _digest(state), "corrupt_checkpoint")
        audit_checkpoint(state)
        world = cls(state["scene"])
        world._state = state
        return world

    def navigate(self, place, operation_id, *, pause_after_charge=False):
        """Use the original operation ID, including when resuming after a dock checkpoint."""
        _require(all(isinstance(v, str) and 0 < len(v.strip()) <= 256 for v in (place, operation_id)),
                 "invalid_identity")
        s, f = self._state, self._floor
        records = s["records"]
        old = next((r for r in records if r["operation_id"] == operation_id), None)
        if old:
            _require(old["place"] == place, "operation_conflict")
            if old["status"] != "WAITING":
                return self._receipt(old)
            record = old
            record["resume_barrier"] = s["barrier"]
        else:
            _require(not records or records[-1]["status"] != "WAITING", "operation_pending")
            _require(len(records) < MAX_OPERATIONS, "operation_budget")
            record = dict(operation_id=operation_id, place=place, legs=[], status="WAITING",
                          reason="", origin=s["position"], barrier=s["barrier"])
            records.append(record)

        def finish(status, reason=""):
            record.update(status=status, reason=reason)
            return self._receipt(record)

        def move(kind, path):
            _require(tuple(s["position"]) == path[0] and
                     s["energy"]-len(path)+1 >= f.reserve, "energy_guard")
            travelled = [list(path[0])]
            record["legs"].append(dict(kind=kind, path=travelled, barrier=s["barrier"]))
            for p in path[1:]:
                s["energy"] -= 1
                s["position"] = list(p)
                travelled.append(s["position"])
                if self._on_step is not None:
                    self._on_step(operation_id, kind, tuple(p), s["energy"])

        def charge():
            _require(tuple(s["position"]) == f.dock, "charge_away_from_dock")
            record["legs"].append(dict(kind="charge", path=[s["position"]], barrier=s["barrier"]))
            s["energy"] = f.capacity

        if place not in f.targets:
            return finish("BLOCKED", "unknown_place")
        origin, goal = tuple(record["origin"]), f.targets[place]
        def route(a, b):
            return _path(f, a, b, s["barrier"])

        direct = route(origin, goal)
        if direct is None:
            return finish("BLOCKED", "no_route")
        # An independent world event invalidates the proposed corridor before movement.
        if (f.scene == "detour" and s["barrier"] == "open" and
                any(not f.clear(p, "partial") for p in direct)):
            record["withdrawn"] = [list(p) for p in direct]
            s["barrier"] = "partial"
            direct = route(origin, goal)
            if direct is None:
                return finish("BLOCKED", "no_detour")
        home = route(goal, f.dock)
        if not home:
            return finish("BLOCKED", "no_safe_return")
        budget = len(direct)-1 + len(home)-1 + f.reserve
        if old or s["energy"] < budget:
            retreat = route(origin, f.dock)
            if not retreat or len(retreat)-1 + budget > f.capacity:
                return finish("BLOCKED", "rejoin_unavailable")
            if not old:
                if len(retreat)-1 + f.reserve > s["energy"]:
                    return finish("BLOCKED", "insufficient_reserve")
                move("return", retreat)
                charge()
                if pause_after_charge:
                    return finish("WAITING", "charged_pending_rejoin")
            # Recompute on the current corridor; never jump to the saved position.
            move("rejoin", route(f.dock, origin))
        move("navigate", direct)
        if place == DOCK:
            charge()
        return finish("SUCCEEDED")

    @staticmethod
    def _receipt(record):
        return {key: record[key] for key in ("operation_id", "place", "status", "reason")}

    def audit(self):
        return audit_checkpoint(self._state)

    def verify(self, operation_id, place):
        self.audit()
        return any(r["operation_id"] == operation_id and r["place"] == place and r["status"] == "SUCCEEDED"
                   for r in self._state["records"])


def _points(raw):
    _require(isinstance(raw, list) and 0 < len(raw) <= 161*146, "invalid_path")
    for pair in raw:
        _require(type(pair) is list and len(pair) == 2 and all(type(n) is int for n in pair), "invalid_point")
    return list(map(tuple, raw))


def _check_path(path, f, barrier):
    # An independent traversal of the source mask, without Floor.clear() or BFS.
    for i, (x, y) in enumerate(path):
        _require(0 <= y < len(f.grid) and 0 <= x < len(f.grid[y]), "out_of_bounds")
        _require(f.grid[y][x] in ".~", "collision")
        _require(y <= (80 if f.scene == "atrium" else 115), "private_area")
        _require(x <= 140 or y < 35 or y > 65, "warehouse_interior")
        if y == 55:
            _require(barrier != "closed" and (barrier != "partial" or x < 15 or x > 145), "closure")
        if i:
            u, v = path[i-1]
            _require(abs(x-u)+abs(y-v) == 1, "discontinuity")


def audit_checkpoint(state):
    """Re-integrate stored displacements from the dock. Never invoke the route planner."""
    _require(state.get("schema") == SCHEMA and state.get("fixture") == FINGERPRINT, "version")
    f = Floor(state["scene"])
    position, energy = f.dock, f.initial
    min_energy, seen = energy, set()
    edits, barrier = dict(state["edits"]), "open"
    _require(all(b in ("closed", "open") for b in edits.values()), "invalid_edit")
    total = entered = exited = reroutes = detour_steps = auto = rejoins = successes = blocked = 0
    records = state["records"]
    _require(len(records) <= MAX_OPERATIONS, "operation_budget")
    expected_rooms = _rooms(f)
    _require(state["rooms"].keys() == expected_rooms.keys(), "station_directory")
    for name, room in state["rooms"].items():
        _require(room["id"] == expected_rooms[name]["id"] and room["name"] == name
                 and type(room["revision"]) is int and room["revision"] > 0
                 and type(room["open"]) is bool and (room["occupied"] is None or type(room["occupied"]) is bool),
                 "station_identity")
    for idx, record in enumerate(records):
        op, place, legs = record["operation_id"], record["place"], record["legs"]
        _require(type(op) is str and 0 < len(op.strip()) <= 256 and op not in seen
                 and record["origin"] == list(position), "duplicate_or_wrong_origin")
        seen.add(op)
        origin, target = position, f.targets.get(place)
        kinds = [leg["kind"] for leg in legs]
        status = record["status"]
        if status == "SUCCEEDED":
            expected = ["navigate"] + (["charge"] if place == DOCK else [])
            _require(kinds in (expected, ["return", "charge", "rejoin"]+expected), "incomplete_trip")
            successes += 1
        elif status == "WAITING":
            _require(kinds == ["return", "charge"] and idx == len(records)-1
                     and "resume_barrier" not in record, "bad_checkpoint")
        elif status == "BLOCKED":
            _require(kinds in ([], ["return", "charge"]) and record["reason"], "false_block")
            blocked += 1
        else:
            raise ValueError("unknown_status")
        barrier = edits.pop(str(2*idx), barrier)
        _require(record["barrier"] == barrier, "bad_corridor")
        if "withdrawn" in record:
            old = _points(record["withdrawn"])
            _check_path(old, f, "open")
            _require(f.scene == "detour" and barrier == "open" and old[0] == origin and old[-1] == target
                     and any(y == 55 and 15 <= x <= 145 for x, y in old), "false_replan")
            barrier = "partial"
            reroutes += 1
            if status == "SUCCEEDED":
                detour_steps += len(next(leg["path"] for leg in legs if leg["kind"] == "navigate")) - len(old)
        for leg in legs:
            kind = leg["kind"]
            path = _points(leg["path"])
            _require(leg["barrier"] == barrier, "barrier_mismatch")
            _require(path[0] == position, "jump")
            _check_path(path, f, barrier)
            if kind == "charge":
                _require(len(path) == 1 and position == f.dock, "charge_contact")
                energy = f.capacity
                if kinds[0] == "return":
                    barrier = edits.pop(str(2*idx+1), barrier)
                    if "resume_barrier" in record:
                        _require(barrier == record["resume_barrier"], "stale_resume")
                continue
            for point in path[1:]:
                before, after = f.grid[position[1]][position[0]], f.grid[point[1]][point[0]]
                entered += before == "~" and after == "."
                exited += before == "." and after == "~"
                position = point
                total += 1
                energy -= 1
                min_energy = min(min_energy, energy)
                _require(energy >= f.reserve, "energy_limit")
            if kind == "return":
                _require(position == f.dock, "dock_missed")
                auto += 1
            if kind == "rejoin":
                _require(position == origin, "rejoin_missed")
                rejoins += 1
            if kind == "navigate":
                _require(position == target, "wrong_entrance")
    barrier = edits.pop(str(2*len(records)), barrier)
    _require(barrier == state["barrier"] and not edits, "unmatched_closure")
    _require(list(position) == state["position"] and energy == state["energy"], "end_state")
    if "sha256" in state:
        _require(state["sha256"] == _digest({k: v for k, v in state.items() if k != "sha256"}), "corrupt_checkpoint")
    return dict(passed=True, building=f.building, operations=len(seen), succeeded=successes, blocked=blocked,
                pending=len(seen)-successes-blocked, steps=total, metres=total/10, entered=entered,
                exited=exited, automatic_charges=auto, rejoins=rejoins, min_soc=round(min_energy/f.capacity, 6),
                reroutes=reroutes, detour_steps=detour_steps, collisions=0, place=f.label(position))
