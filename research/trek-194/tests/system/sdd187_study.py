"""Frozen SDD-187 protocol. Run with -m tests.system.sdd187_study, never in repository CI."""

import argparse
import json
import tempfile
from hashlib import sha256
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest, encode
from navigation.initiative.semantics import known
from tests.system import sdd187_floor as floor
from tests.system import sdd190_world as practice
from tests.system.sdd187_agent import MODEL, PARAMS, ROOT, check, run
from tests.system.sdd188_native import WEIGHT, matrix
from tests.system.sdd189_adapter import local_adapter

SOURCES = (
    "agent/service.py",
    "agent/initiative.py",
    "agent/mission_advice.py",
    "agent/model_advice.py",
    "agent/soft_runtime.py",
    "model_provider/provider.py",
    "edge_contracts/initiative.py",
    "edge_contracts/model_advice.py",
    "edge_contracts/model_receipt.py",
    "edge_contracts/action_intent.py",
    "agent/kernel/authorization.py",
    "agent/kernel/worker.py",
    "navigation/open_floor/journal.py",
    "navigation/initiative/semantics.py",
    "navigation/initiative/policy.py",
    "navigation/initiative/session.py",
    "navigation/initiative/runtime.py",
    "tests/system/sdd187_agent.py",
    "tests/system/sdd187_floor.py",
    "tests/system/sdd187_study.py",
    "tests/system/sdd190_world.py",
    "tests/system/sdd190_holdout.py",
    "tests/system/sdd190_mixed.py",
    "tests/system/sdd189_adapter.py",
    "tests/system/tro_native/site.py",
    "tests/system/tro_mission/world.py",
)
EXTRA = [
    (
        "先到仓库，再把所有工作站检查一遍，按需送一件要求的用品，最后回桩。",
        ["visit", "inspect", "inspect", "pick", "place"],
    ),
    (
        "检查全部工作站，按反馈送一件所需用品，送好以后再去仓库，最终返回起点。",
        ["inspect", "inspect", "pick", "place", "visit"],
    ),
]


def freeze():
    return dict(
        parameters=PARAMS,
        weight=WEIGHT,
        sources={
            name: sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for name in SOURCES
        },
    )


def write(path, value):
    with path.open("xb") as handle:
        handle.write(encode(value) + b"\n")


def read(path):
    return json.loads(path.read_bytes())


def identity(url):
    with build_opener(ProxyHandler({})).open(url + "/api/tags", timeout=5) as response:
        model = next(row for row in json.load(response)["models"] if row["name"] == MODEL)
    require(model["digest"] == WEIGHT and model["details"]["quantization_level"] == "Q4_K_M", "weight")
    return dict(name=MODEL, weight=WEIGHT, details=model["details"])


def extra(site, sequence, report):
    effects = site.receipts
    business = [r["command"] for r in effects if r["command"]["kind"] not in ("move", "charge")]
    return (
        check(site, report)
        and [c["kind"] for c in business] == sequence
        and next(r["value"] for r in effects if r["command"]["kind"] == "visit") == "已到访仓库"
    )


def trials(held):
    for spec in matrix(held):
        key = spec["trial_id"]
        yield key, "floor" if key.startswith("P2") else "rewrite", spec, floor
    from tests.system import sdd190_holdout as holdout

    for env, group in ((holdout, "unseen"), (practice, "development")):
        for case in env.cases():
            yield group + "-" + case["id"], group, case, env
    from tests.system import sdd190_mixed as mixed

    for case in mixed.cases():
        yield "blind-" + case["id"], "blind", case, mixed
    for index, (order, _) in enumerate(EXTRA):
        yield "mixture-" + str(index), "mixture", dict(practice.development(), text=order), practice


def run_trial(key, group, spec, env, adapter, make_factory=None):
    text = spec["text"]
    site = env.World(practice.development() if group == "mixture" else spec)
    verify = None
    if group == "mixture":
        order = EXTRA[int(key[-1])][1]
        verify = lambda report: extra(site, order, report)
    view = digest(site.view())
    factory = make_factory(site, adapter) if make_factory else None
    row = run(text, site, adapter, verify=verify, factory=factory)
    row.update(key=key, group=group, spec=spec, initial=view, known=known(text))
    if env is floor:
        row.update(
            attempts=site.native.row["attempts"],
            edits=site.native.row["edits"],
            world=site.native.row["world_sha256"],
        )
    return row


def study(folder, sealed, url):
    require(freeze() == read(folder / "freeze.json"), "changed")
    held = read(sealed)
    matrix(held)
    meta = identity(url)
    write(folder / "opened.json", dict(model=meta, rewrites=held))
    with tempfile.TemporaryDirectory() as tmp, local_adapter(tmp, url, MODEL) as adapter:
        for key, group, spec, env in trials(held):
            require(identity(url) == meta, "model_changed")
            row = run_trial(key, group, spec, env, adapter)
            write(folder / (key + ".json"), row)
            print(
                key,
                row["state"],
                row["llm_calls"],
                len(row["effects"]),
                row["audit"]["success"],
                [c["error"] for c in row["calls"] if c["error"]],
                flush=True,
            )
    require(identity(url) == meta and freeze() == read(folder / "freeze.json"), "changed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--sealed", type=Path)
    args = parser.parse_args()
    if args.sealed:
        require(args.port and 0 < args.port < 65536, "need_local_port")
        study(args.folder, args.sealed, "http://127.0.0.1:" + str(args.port))
    else:
        args.folder.mkdir(parents=True, exist_ok=False)
        write(args.folder / "freeze.json", freeze())


if __name__ == "__main__":
    main()
