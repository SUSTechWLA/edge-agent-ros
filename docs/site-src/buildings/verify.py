"""SDD-157. Check frozen records offline, without executing JS or the research tree.

./scripts/project-python.ps1 -B docs/site-src/buildings/verify.py --research <research-root>
Add --write to regenerate the public event list. The default is read-only.
"""
import argparse
import hashlib
import json
from pathlib import Path

SITE = Path(__file__).resolve().parents[2] / "site"
BUILDINGS = "docs/evidence/sdd152/buildings.json"
MOVING = "docs/evidence/sdd155/moving.json"
# LF-normalized inputs reviewed with sdd155_geometry, sdd152_building and sdd155_moving.
MAP_SHA = "d5bfbb7e74ec945841867551bffb632027402642ba1de0dc129d062b4a2687cf"
MOVING_SHA = "a05e2b533573acc684f97efd5d5e524d2c7b3b0399ee56293f82b6adcc3e1e8b"
STATIONS = (("前台", "front", "clear"), ("车间", "workshop", "unknown"), ("实验室", "lab", "occupied"))


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def read(path, digest):
    data = path.read_bytes().replace(b"\r\n", b"\n")
    check(hashlib.sha256(data).hexdigest() == digest, f"unexpected record {path.name}")
    return data.decode("utf-8")


def dialogue(moving, buildings):
    check(moving["order"] == buildings["order"] ==
          "先到前台，再去仓库，最后去实验室。只在门口观察，有人或看不清就标记待复核，最后报告。", "order")
    edit = buildings["edit"]
    check(edit == "仓库先别去了，换成车间，最后一站照旧。" and moving["revisions"] == 1, "revision")
    ticks = moving["ticks"]
    first = moving["trial"]["checkpoint"]["records"][0]["legs"][0]["path"]
    check(first[1:] == [t["position"] for t in ticks], "E2 timed cells")
    previous = 0
    for i, tick in enumerate(ticks, 1):
        check(tick["operation_id"] == "trip/step/1" and tick["kind"] == "navigate"
              and tick["energy"] == 4000-i and previous < tick["ns"], "E2 timed motion")
        previous = tick["ns"]
    requests = moving["requests"]
    query = "咱们到哪儿了，后面还得跑哪几个地方？"
    for req, step, text in zip(requests, (2, 6, 10), (query, edit, edit), strict=True):
        a, b = req["start_ns"], req["end_ns"]
        check(req["steps_before"] == req["steps_after"] == step
              and ticks[step-1]["ns"] <= a < b < ticks[step]["ns"]
              and req["elapsed_ms"] == round((b-a)/1e6, 3), "E2 request timing")
        reply = req["reply"]
        seq = reply["sequence"]
        changed = text == edit
        check(req["text"] == text
              and req["request_id"] == reply["request_id"] == ("change" if changed else "where")
              and reply["id"] == reply["trace_id"] == "trip"
              and reply["decision"] == ("revised" if changed else "status")
              and reply["position"]["active"] == seq["active"] == 0
              and reply["position"]["revision"] == seq["revision"] == int(changed)
              and seq["stages"] == ["前往前台", "前往车间" if changed else "前往仓库", "前往实验室"], "E2 reply")
    check(requests[1]["reply"] == requests[2]["reply"], "non-idempotent retry")
    # SDD-152 Building.execute uses this order before releasing the first tool.
    # Its archive records the phase, not individual HTTP receipts or timestamps.
    check(buildings["simulation"]["change"] == "after first dispatch, before first grid step", "edit phase")
    return [req["steps_before"] for req in requests]


def match_path(leg, path, stage, record):
    """Expand the public corners into grid cells, including the stationary charge."""
    points = leg["points"]
    cells = [points[0]]
    for (x, y), (u, v) in zip(points, points[1:]):
        dx, dy = u-x, v-y
        check(bool(dx) != bool(dy), "non-cardinal segment")
        length = abs(dx) + abs(dy)
        cells.extend([[x+dx*i//length, y+dy*i//length] for i in range(1, length+1)])
    check(leg["stage"] == stage and leg["op"] == record["operation_id"]
          and leg["place"] == record["place"] and leg["metres"] == (len(path)-1)/10
          and cells == path, f"route mismatch at stage {stage}")


def station(trial, scene, stage, position):
    i = stage-1
    place, kind, result = STATIONS[i]
    node = trial["mission"]["stations"][i]
    visit = trial["visits"][i]
    sample = visit["sample"]
    op = f"trip/step/{stage}"
    arrival = visit["arrival"]
    check(node["state"] == "verified" and node["place"] == sample["binding"]["label"] == place
          and node["operation_id"] == sample["operation_id"] == visit["stop"]["tool_operation_id"] == op
          and visit["stop"]["verified"]
          and visit["stop"]["event_id"] == arrival["stop_event_id"] == sample["stop_event_id"]
          and arrival["observed_map_xy"] == [x/10 for x in position] and position == scene["targets"][place],
          f"arrival at {kind}")
    decisions = visit["decisions"]
    check([(d["service"], d["verdict"], d["operation_id"]) for d in decisions] ==
          [("verify.arrival", "pass", op), ("verify.visit", "pass", op)], f"verification at {kind}")
    observed = {False: "clear", None: "unknown", True: "occupied"}[sample["occupied"]]
    check(sample["open"] and observed == result == decisions[1]["evidence"]["outcome"]
          == node["observation"]["outcome"] == trial["observations"][i]
          and scene["stations"][i] == dict(name=place, result=result), f"observation at {kind}")
    return dict(kind=kind, result=result)


def replay(key, scene, trial, source, digest, requests):
    state, world = trial["checkpoint"], trial["world"]
    check(key == trial["scene"] == state["scene"] and trial["fault"] is None and trial["complete"]
          and trial["status"] == "SUCCEEDED" and trial["revision"] == 1
          and state["sha256"] == trial["checkpoint_sha256"] == scene["checkpoint_sha256"]
          and scene["building"] == world["building"] and len(state["records"]) == len(STATIONS), key)
    events = [dict(step=0, kind="start")]
    events.extend(dict(step=n, kind=k) for n, k in zip(requests, ("query", "revise", "retry"), strict=True))
    # SDD-155 Floor uses one energy unit per cell. Charge is a zero-distance event.
    capacity, initial = (600, 240) if key == "recharge" else (4000, 4000)
    energy, steps, index = initial, 0, 0
    position = scene["targets"]["充电桩"]
    for stage, record in enumerate(state["records"], 1):
        check(record["origin"] == position and record["status"] == "SUCCEEDED"
              and record["operation_id"] == f"trip/step/{stage}" and record["place"] == STATIONS[stage-1][0], key)
        if key == "detour" and stage == 2:
            match_path(scene["withdrawn"], record["withdrawn"], stage, record)
            check(scene["barrier"]["stage"] == stage and scene["barrier"]["points"] == [[15, 55], [145, 55]]
                  and any(y == 55 and 15 <= x <= 145 for x, y in record["withdrawn"])
                  and len(record["legs"][0]["path"])-len(record["withdrawn"]) == world["detour_steps"] == 132,
                  "Hall withdrawn route")
            events.append(dict(step=steps, kind="closure"))
        for leg in record["legs"]:
            kind, path = leg["kind"], leg["path"]
            check(position == path[0] and scene["legs"][index]["kind"] == kind, "leg boundary")
            match_path(scene["legs"][index], path, stage, record)
            index += 1
            if kind == "return":
                events.append(dict(step=steps, kind="return"))
            if kind == "charge":
                dock = trial["dock_checkpoint"]
                pending = dock["records"][-1]
                check(path == [scene["targets"]["充电桩"]] and dock["position"] == position
                      and dock["energy"] == capacity and pending["status"] == "WAITING"
                      and pending["reason"] == "charged_pending_rejoin" and pending["legs"] == record["legs"][:2]
                      and pending["operation_id"] == record["operation_id"] == "trip/step/2", "dock checkpoint")
                events.append(dict(step=steps, kind="charge", before=energy, after=capacity))
                energy = capacity
            for x, y in path[1:]:
                steps += 1
                energy -= 1
                if key == "detour" and stage == 2 and y == 55:
                    check(leg["barrier"] == "partial" and (x < 15 or x > 145), "Hall closure")
                    events.append(dict(step=steps, kind="detour"))
            position = path[-1]
            if kind == "rejoin":
                check(position == record["origin"] and record["resume_barrier"] == leg["barrier"], "rejoin")
                events.append(dict(step=steps, kind="rejoin"))
        events.append(dict(step=steps, **station(trial, scene, stage, position)))
    check(index == len(scene["legs"]) and energy == state["energy"] and position == state["position"]
          and steps == world["steps"] and steps/10 == world["metres"] == scene["metres"], "totals")
    return dict(building=world["building"], source=source, source_sha256_lf=digest,
                checkpoint_sha256=state["sha256"], steps=steps, metres=steps/10,
                initial=initial, capacity=capacity, remaining=energy, events=events)


def build(root):
    script = read(SITE/"trek-map.js", MAP_SHA).strip()
    prefix = "window.TREK_MAP = "
    check(script.startswith(prefix) and script.endswith(";"), "map assignment")
    geometry = json.loads(script[len(prefix):-1])
    check(geometry["source"] == BUILDINGS and geometry["cell_m"] == .1, "map source")
    digest = geometry["source_sha256_lf"]
    buildings = json.loads(read(root/BUILDINGS, digest))
    moving = json.loads(read(root/MOVING, MOVING_SHA))
    requests = dialogue(moving, buildings)
    # E2 uses only the moving trial. SDD-152 also contains an E2 run with
    # the same route hash, but that run's dialogue precedes all movement.
    sources = {"atrium": (moving["trial"], MOVING, MOVING_SHA, requests),
               "detour": (buildings["trials"][1], BUILDINGS, digest, [0, 0, 0]),
               "recharge": (buildings["trials"][2], BUILDINGS, digest, [0, 0, 0])}
    scenes = {}
    for key, (trial, source, sha, steps) in sources.items():
        check(trial["checkpoint"]["fixture"] == geometry["fixture"], "fixture")
        scenes[key] = replay(key, geometry["scenes"][key], trial, source, sha, steps)
    return dict(schema="trek.building_replays.v1", fixture=geometry["fixture"], cell_m=.1, scenes=scenes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research", type=Path, required=True, help="Checkout containing the frozen JSON archives")
    parser.add_argument("--write", action="store_true", help="Regenerate runs.js after all checks")
    args = parser.parse_args()
    data = build(args.research)
    output = SITE/"buildings"/"runs.js"
    script = "window.TREK_RUNS = " + json.dumps(data, separators=(",", ":"), allow_nan=False) + ";\n"
    if args.write:
        output.parent.mkdir(exist_ok=True)
        output.write_text(script, encoding="utf-8", newline="\n")
    check(output.read_text(encoding="utf-8") == script, "runs.js differs from the reviewed records")
    for run in data["scenes"].values():
        print(run["building"], run["steps"], "steps", run["metres"], "m", len(run["events"]), "events")


if __name__ == "__main__":
    main()
