"""SDD-161. Isolated floor simulator and external replay. No strategy imports."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

from tests.system.sdd155_world import FINGERPRINT, Floor

W, H, RES = 40, 31, .4
START, DOCK = (20, 7), (19, 7)
INITIAL, CAPACITY, RESERVE = 50, 180, 10
RANGE = 6

# The simulated exterior observation points and contents are held by the world.
# An entity number conveys neither its category nor the number of other stations.
_ROOMS = {
    "atrium": (
        ("52", "松风", "会议室", "中区", (21, 9), "clear"),
        ("73", "听雨", "会议室", "西区", (4, 14), "occupied"),
        ("14", "云海", "会议室", "北区", (18, 17), "unknown"),
        ("96", "听雨", "会议室", "东区", (32, 12), "clear"),
        ("28", "松风", "会议室", "西区", (8, 9), "closed"),
        ("31", "松风", "办公室", "中区", (23, 15), "occupied"),
    ),
    "detour": (
        ("33", "观澜", "会议室", "中区", (22, 8), "clear"),
        ("27", "远山", "会议室", "西区", (4, 19), "unknown"),
        ("62", "观澜", "会议室", "北区", (22, 22), "occupied"),
        ("45", "远山", "会议室", "东区", (34, 20), "closed"),
        ("85", "青松", "会议室", "西区", (16, 7), "closed"),
        ("18", "远山", "茶水间", "中区", (25, 8), "clear"),
    ),
    "recharge": (
        ("65", "清风", "会议室", "中区", (18, 9), "clear"),
        ("49", "竹影", "会议室", "西区", (4, 22), "closed"),
        ("15", "听雨", "会议室", "北区", (26, 25), "unknown"),
        ("07", "竹影", "会议室", "东区", (32, 14), "clear"),
        ("92", "清风", "会议室", "西区", (8, 15), "occupied"),
        ("56", "清风", "办公室", "中区", (24, 10), "unknown"),
    ),
}
SCENES = tuple(_ROOMS)
_FIELDS = {"task_id", "trace_id", "operation_id", "revision", "map_id", "frame", "kind", "point"}


def _require(ok, code):
    if not ok:
        raise ValueError(code)


def _wire(data):
    # A bool, float or string cannot substitute for an integer in a replay.
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _footprint(point):
    x, y = point
    return {(x+i, y+j) for i in (-1, 0, 1) for j in (-1, 0, 1)}


def _distances(free):
    """Only observed 3x3 footprints qualify for a return route."""
    safe = {p for p in free if _footprint(p) <= free}
    _require(DOCK in safe, "dock_not_observed")
    queue, distances = [DOCK], {DOCK: 0}
    for x, y in queue:
        for p in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
            if p in safe and p not in distances:
                queue.append(p)
                distances[p] = distances[x, y] + 1
    return distances


def _rays():
    for dy in range(-RANGE, RANGE+1):
        for dx in range(-RANGE, RANGE+1):
            if dx*dx + dy*dy <= RANGE*RANGE:
                steps = max(abs(dx), abs(dy))
                yield dx, dy, tuple((round(dx*i/steps), round(dy*i/steps)) for i in range(1, steps))


_RAYS = tuple(_rays())


class _Layout:
    def __init__(self, scene):
        _require(scene in _ROOMS, "unknown_scene")
        floor = Floor(scene)
        self.free = {(x, y) for y in range(H) for x in range(W)
                     if all(floor.clear((4*x+i, 4*y+j), "open") for i in range(4) for j in range(4))}
        self.map_id = f"sdd161-v2-{floor.building}-{FINGERPRINT[:12]}"
        self.doors = {}
        self.contents = {}
        reachable = _distances(self.free)
        _require(START in reachable and START != DOCK, "invalid_start")
        for token, label, category, zone, point, outcome in _ROOMS[scene]:
            entity = floor.building + "-" + token
            _require(point in reachable and point not in self.doors and point not in (START, DOCK)
                     and entity not in self.contents, "invalid_fixture")
            self.doors[point] = dict(entity_id=entity, label=label, category=category,
                                     zone=zone, point=list(point))
            self.contents[entity] = outcome

    def observe(self, pose, frame, energy):
        cells, doors = [], []
        x, y = pose
        for dx, dy, ray in _RAYS:
            p = x+dx, y+dy
            if (0 <= p[0] < W and 0 <= p[1] < H and
                    all((x+i, y+j) in self.free for i, j in ray)):
                cells.append([*p, 0 if p in self.free else 100])
                if p in self.doors:
                    doors.append(deepcopy(self.doors[p]))
        return dict(map_id=self.map_id, frame=frame, width=W, height=H, pose=list(pose),
                    dock=list(DOCK), energy=energy, capacity=CAPACITY, reserve=RESERVE,
                    cells=cells, doors=doors)


def _validate(command):
    _require(type(command) is dict, "invalid_command")
    kind = command.get("kind")
    _require(kind in ("move", "inspect", "charge") and
             set(command) == (_FIELDS | {"entity_id"} if kind == "inspect" else _FIELDS),
             "invalid_command_shape")
    for key in ("operation_id", "task_id", "trace_id", "map_id"):
        value = command[key]
        _require(type(value) is str and value.strip() and len(value) <= 512, "invalid_identity")
    point = command["point"]
    _require(type(point) is list and len(point) == 2 and all(type(n) is int for n in point), "invalid_point")
    for key in ("frame", "revision"):
        _require(type(command[key]) is int and command[key] >= 0, "invalid_counter")
    return kind, tuple(point), command["operation_id"]


def _event(command):
    return "world-" + sha256(_wire(command).encode()).hexdigest()[:32]


def _charge_samples(operation, before):
    return [dict(operation_id=operation, contact_engaged=True, current_a=5.0,
                 soc_pct=round(100 * (before + (CAPACITY-before)*n/3) / CAPACITY, 6))
            for n in (1, 2, 3)]


class World:
    """One serial simulation. The planner restarts separately from this station."""

    def __init__(self, scene):
        self._layout = _Layout(scene)
        self._pose, self._energy, self._frame = START, INITIAL, 0
        self._receipts = {}
        self._owner = None
        self._pending = None
        self.acceptances = []
        self.queries = []
        self._known = set()
        self._refresh()

    def _refresh(self):
        self._observation = self._layout.observe(self._pose, self._frame, self._energy)
        prior = len(self._known)
        self._known.update((x, y) for x, y, value in self._observation["cells"] if not value)
        if len(self._known) != prior:
            self._return = _distances(self._known)

    def truth(self):
        """External audit only. Never serialise this as a planner observation."""
        return [dict(deepcopy(d), outcome=self._layout.contents[d["entity_id"]])
                for d in self._layout.doors.values()]

    def observe(self):
        return deepcopy(self._observation)

    def query(self, op_id):
        self.queries.append(op_id)
        return deepcopy(self._receipts.get(op_id))

    def accept(self, command):
        kind, point, operation = _validate(command)
        _require(self._pending is None and operation not in self._receipts, "already_admitted")
        owner = command["task_id"], command["trace_id"]
        _require(self._owner is None or self._owner == owner, "wrong_owner")
        _require(command["frame"] == self._frame and command["map_id"] == self._layout.map_id, "stale_observation")
        energy = self._energy
        extra = {}
        if kind == "move":
            _require(abs(point[0]-self._pose[0])+abs(point[1]-self._pose[1]) == 1, "nonlocal_move")
            _require(_footprint(point) <= self._known and point in self._return, "unsafe_move")
            energy -= 1
            _require(energy >= RESERVE + self._return[point], "insufficient_return_energy")
        elif kind == "inspect":
            door = self._layout.doors.get(point)
            _require(point == self._pose and door and command["entity_id"] == door["entity_id"], "wrong_door")
            entity = door["entity_id"]
            extra = dict(entity_id=entity, outcome=self._layout.contents[entity])
        else:
            _require(self._pose == point == DOCK and energy < CAPACITY, "invalid_charge")
            extra = dict(samples=_charge_samples(operation, energy))
            energy = CAPACITY
        receipt = dict(command=deepcopy(command), frame=self._frame+1, pose=list(point), energy=energy,
                       stopped=True, event_id=_event(command), **extra)
        self._pending = receipt, point, owner
        self.acceptances.append(dict(operation_id=operation, revision=command["revision"],
                                     frame=self._frame, command_sha256=sha256(_wire(command).encode()).hexdigest()))

    def finish(self):
        _require(self._pending is not None, "no_admitted_action")
        receipt, point, owner = self._pending
        self._pending = None
        operation, energy = receipt["command"]["operation_id"], receipt["energy"]
        self._receipts[operation] = receipt
        self._pose, self._energy, self._frame, self._owner = point, energy, self._frame+1, owner
        self._refresh()
        return deepcopy(receipt)

    def execute(self, command):
        _, _, operation = _validate(command)
        if operation in self._receipts:
            _require(_wire(self._receipts[operation]["command"]) == _wire(command), "operation_conflict")
            return self.query(operation)
        self.accept(command)
        return self.finish()


def audit_world(scene, records):
    """Reconstruct a complete world history without trusting controller state or executing commands."""
    _require(type(records) is list and records, "empty_records")
    layout = _Layout(scene)
    known, operations, visits = set(), set(), []
    pose, energy, minimum = START, INITIAL, INITIAL
    owner, moves, charges = None, 0, 0
    for frame, record in enumerate(records):
        _require(type(record) is dict and set(record) == {"observation", "command", "receipt"},
                 "invalid_record")
        observation = layout.observe(pose, frame, energy)
        _require(_wire(record["observation"]) == _wire(observation), "observation_mismatch")
        prior = len(known)
        known.update((x, y) for x, y, value in observation["cells"] if value == 0)
        if len(known) != prior:
            cost = _distances(known)
        command = record["command"]
        kind, point, operation = _validate(command)
        identity = command["task_id"], command["trace_id"]
        _require(owner is None or identity == owner, "wrong_owner")
        owner = identity
        _require(command["frame"] == frame and command["map_id"] == layout.map_id, "stale_observation")
        _require(operation not in operations, "duplicate_operation")
        operations.add(operation)
        evidence = {}
        if kind == "move":
            x, y = pose
            _require(point in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)), "nonlocal_move")
            _require(_footprint(point) <= layout.free and _footprint(point) <= known
                     and point in cost, "unsafe_move")
            energy -= 1
            _require(energy - cost[point] >= RESERVE, "insufficient_return_energy")
            pose = point
            moves += 1
            minimum = min(energy, minimum)
        elif kind == "inspect":
            _require(point == pose and pose in layout.doors, "wrong_door")
            entity = layout.doors[pose]["entity_id"]
            _require(command["entity_id"] == entity, "wrong_door")
            evidence.update(entity_id=entity, outcome=layout.contents[entity])
            visits.append(entity)
        else:
            _require(point == pose == DOCK and energy < CAPACITY, "invalid_charge")
            evidence.update(samples=_charge_samples(operation, energy))
            charges += 1
            energy = CAPACITY
        expected = dict(command=command, frame=frame+1, pose=list(pose), energy=energy, stopped=True,
                        event_id=_event(command), **evidence)
        _require(_wire(record["receipt"]) == _wire(expected), "receipt_mismatch")
    _require(pose == START, "not_returned_to_start")
    return dict(moves=moves, charges=charges, visits=visits, final_pose=list(pose),
                final_energy=energy, min_energy=minimum, frames=len(records))
