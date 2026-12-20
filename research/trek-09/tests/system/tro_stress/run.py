"""Paired late edits with persistent misclassification in an isolated station."""
from __future__ import annotations

from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
from itertools import product
import gzip
from pathlib import Path
import platform
from random import Random

from navigation.open_floor.continuation import Session
from navigation.open_floor.journal import Journal
from tests.system.tro_mission.world import Station, truth, SEARCH, INSPECT, TEXT, EDITS, wire, digest, require

ROOT = Path(__file__).resolve().parents[3]
SEEDS = range(172000, 172048)
FAMILIES = (SEARCH, INSPECT)
TIMES = ("unchanged", "first_move", "after_check")
DIRECTIONS = ("hide", "include")
METHODS = ("local", "registry", "common")
ARMS = ["clean"]+[d+"_"+m for d, m in product(DIRECTIONS, METHODS)]
EXCLUDE = {SEARCH:"red", INSPECT:"东区"}
ALTERNATIVE = {SEARCH:"blue", INSPECT:"西区"}
LIMIT = 180


def design():
    for seed in SEEDS:
        for family, timing in product(FAMILIES, TIMES):
            arms = ARMS.copy()
            Random(f"sdd172:{seed}:{family}:{timing}").shuffle(arms)
            for arm in arms:
                yield dict(seed=seed, family=family, timing=timing, arm=arm)


def sources():
    paths = ["navigation/open_floor/continuation.py", "navigation/open_floor/journal.py",
             "navigation/open_floor/__init__.py", "edge_contracts/open_floor.py",
             "tests/system/tro_mission/world.py", "tests/system/tro_stress/run.py"]
    return {name:sha256((ROOT/name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for name in paths}


def fixture(p):
    world = truth("stress-"+str(p["seed"]), p["seed"], p["family"])
    group = EXCLUDE[p["family"]]
    direction, _, method = p["arm"].partition("_")
    # hide: wrongly exclude a retained entity. include: wrongly retain an excluded entity.
    eligible = sorted(d["id"] for d in world["entities"]
                      if (d["group"] == group) == (direction == "include"))
    bad = None if direction == "clean" else Random(p["seed"]*7 + int(direction == "hide")).choice(eligible)
    wrong = group if direction == "hide" else ALTERNATIVE[p["family"]]
    reader = None
    if method in ("registry", "common"):
        ledger = {d["id"]: dict(d, site=world["site"]) for d in world["entities"]}
        if method == "common":
            ledger[bad]["group"] = wrong
        reader = ledger.get
    return world, bad, wrong, reader


def sense(raw, bad, wrong):
    local = deepcopy(raw)
    for item in local["entities"]:
        if item["id"] == bad:
            item["group"] = wrong
    return local


def bind(view, read, cache):
    """The test adapter can look up only keys already present in this local view."""
    out = deepcopy(view)
    if read is not None:
        for d in out["entities"]:
            key = d["id"]
            if key not in cache:
                cache[key] = read(key)
            entry = cache[key]
            require(isinstance(entry, dict) and entry.get("id") == key and entry.get("site") == view["site"]
                    and entry.get("node") == d["node"] and isinstance(entry.get("group"), str)
                    and entry["group"].strip(), "unbound_registry")
            d["group"] = entry["group"]
    return out


def trial(p):
    world, bad, wrong, lookup = fixture(p)
    classes = {x["id"]:x["group"] for x in world["entities"]}
    task = digest(p)[:20]
    sim = Station(world, task)
    row = dict(plan=p, task=task, world_hash=digest(world), affected=bad, records=[], amendment=None,
               report=None, halt=None, text=TEXT[p["family"]])
    cache = {}
    with Journal(":memory:") as db:
        session = Session(db, task, task+"-trace", "station-1")
        session.request("start", "start", text=row["text"], site=world["site"])

        def edit(trigger):
            text = EDITS[p["family"]][0]
            ans = session.request("revision", "edit", text=text, revision=0)
            require(session.request("revision", "edit", text=text, revision=0) == ans, "replayed_edit")
            row["amendment"] = dict(trigger=trigger, text=text, reply=ans)

        try:
            for i in range(LIMIT):
                sensed = sense(sim.view(), bad, wrong)
                view = bind(sensed, lookup, cache)
                decision = session.request(f"d{i}", "step", view=view)
                sample = dict(local=digest(sensed), used=digest(view))
                if "report" in decision:
                    row.update(report=decision["report"], final=sample)
                    break
                sim.accept(decision, int(bool(row["amendment"])))
                if i == 0 and p["timing"] == "first_move":
                    require(decision["kind"] == "move", "missed_trigger")
                    edit(decision["operation_id"])
                receipt = sim.effect()
                reply = session.request(f"a{i}", "ack", witness=receipt)
                row["records"].append(dict(sample, receipt=receipt, ack=reply))
                if (p["timing"] == "after_check" and row["amendment"] is None
                        and classes.get(decision["entity"]) == EXCLUDE[p["family"]]):
                    edit(decision["operation_id"])
            else:
                row["halt"] = "step_limit"
        except (ValueError, KeyError, TypeError) as exc:
            row["halt"] = f"{type(exc).__name__}: {exc}"
        events = db.events(task)
        row.update(commits=len(events), head=events[-1]["event_id"], registry_reads=len(cache))
    return row


def run(folder):
    folder.mkdir(parents=True, exist_ok=False)
    src = sources()
    plan = list(design())
    meta = dict(schema="trek.stress.v1", sources=src, plan=plan, python=platform.python_version(),
                platform=platform.platform(), controller="1.0.0", limit=LIMIT)
    (folder/"design.json").write_bytes(wire(meta)+b"\n")
    hashes = {}
    for offset in range(0, len(plan), 126):
        name = f"trials-{offset//126:02}.jsonl.gz"
        rows = [trial(p) for p in plan[offset:offset+126]]
        packed = gzip.compress(b"".join(wire(row)+b"\n" for row in rows), mtime=0)
        (folder/name).write_bytes(packed)
        hashes[name] = sha256(packed).hexdigest()
        print(name, len(rows), sum(bool(row["report"]) for row in rows), "reports", flush=True)
    require(src == sources(), "source_drift")
    (folder/"hashes.json").write_bytes(wire(hashes)+b"\n")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
