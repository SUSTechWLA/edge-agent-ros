"""SDD-194. Six predeclared arms, one original submission per simulated mission."""
from hashlib import sha256
from pathlib import Path
import sys

from agent.mission_routing import MissionRouting
from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest
from navigation.initiative import semantics
from tests.system import sdd187_study as old, sdd193_study as baseline, sdd194_extra
from tests.system.orin_qwen_probe import direct_identity
from tests.system.sdd187_study import ROOT, read, run, write
from tests.system.sdd194_adapter import BUDGET, CLOUD, MODES, routes
from tests.system.sdd194_floor import ConstraintWorld

URL = "http://127.0.0.1:8134"
LOCAL_PROFILE = dict(baseline.PROFILE, url=URL)
CLOUD_PROFILE = dict(model=CLOUD, timeout_s=40, think=False, options=dict(temperature=0, num_predict=256), url=URL)
SOURCES = ("agent/mission_routing.py", "edge_contracts/mission_constraints.py", "tests/system/sdd194_study.py",
           "tests/system/sdd194_extra.py", "tests/system/sdd194_adapter.py", "tests/system/sdd194_floor.py",
           "tests/system/sdd194_run.ps1", "docs/evidence/sdd188/held.json")


def trials():
    first = list(old.trials(read(baseline.SEALED)))
    more = list(sdd194_extra.trials())
    require(len(first) == 54 and len(more) == 16 and len({t[0] for t in first + more}) == 70, "matrix")
    return first + more


def world(key, group, spec, env, adaptive):
    if adaptive and env is old.floor:
        return ConstraintWorld(spec), None
    if group == "mixture":
        site = old.practice.World(old.practice.development())
        order = old.EXTRA[int(key[-1])][1]
        return site, lambda report: old.extra(site, order, report)
    return env.World(spec), None


def freeze(arm):
    sources = baseline.freeze("llamacpp")["sources"]
    extra = ("tests/system/sdd194_long.py",) if arm == "G" else ()
    for name in SOURCES + extra:
        sources[name] = sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    require(sources["tests/system/sdd194_extra.py"] ==
            "9c60f3d4f4543585e33bcb3809abce0b25740125dc0abd8609bde769316b6035", "extra_changed")
    if arm == "G":
        require(sources["tests/system/sdd194_long.py"] ==
                "b08fe95192f260663e267b5b2b68541a624aeed4e59729838881b3f2e5ab14f9", "graph_changed")
    return dict(arm=arm, adaptive=arm not in ("A", "B"), local=LOCAL_PROFILE, cloud=CLOUD_PROFILE,
                cloud_limit=BUDGET[arm], routes=routes(arm), mode=MODES[arm], sources=sources, timeout_s=90)


def submission(arm, key, group, spec, env):
    adaptive = arm not in ("A", "B")
    site, verify = world(key, group, spec, env, adaptive)
    text = spec["text"]
    initial = digest(site.view())
    roles = semantics.roles(site.catalog(), adaptive=adaptive, compact=arm == "H")

    def factory(authorize):
        def egress(grant):
            payload = grant["payload"]
            prompt, schema = roles[grant["role"]]
            return (grant["context"]["task_id"] == "shift" and grant["provider"] == "deepseek"
                    and grant["upstream_model"] == payload["model"] == CLOUD and payload["format"] == schema
                    and payload["messages"][0] == dict(role="system", content=prompt)
                    and payload["options"] == CLOUD_PROFILE["options"] and payload["think"] is False
                    and grant["input_sha256"] == digest(payload))

        return MissionRouting(roles, authorize, mode=MODES[arm], routes=routes(arm), local=LOCAL_PROFILE,
                              cloud=CLOUD_PROFILE, connected=lambda: BUDGET[arm] > 0, authorize_egress=egress)

    row = run(text, site, URL, verify=verify, factory=factory, adaptive=adaptive, compact=arm == "H")
    row.update(key=key, group=group, spec=spec, initial=initial, known=semantics.known(text))
    if env is old.floor:
        row.update(attempts=site.native.row["attempts"], edits=site.native.row["edits"],
                   world=site.native.row["world_sha256"])
    return row


def study(folder, arm):
    frozen = freeze(arm)
    (folder / "rows").mkdir()
    write(folder / "freeze.json", frozen)
    if arm == "G":
        from tests.system import sdd194_long
        jobs = list(sdd194_long.trials())
        require(len(jobs) == len({job[0] for job in jobs}) == 12, "long_matrix")
    elif arm == "probe":
        jobs = [("practice", "practice", old.practice.development(), old.practice)]
    else:
        jobs = trials()
    local = MODES[arm] != "cloud"
    meta = direct_identity("model:11434") if local else None
    write(folder / "opened.json", dict(model=meta, keys=[job[0] for job in jobs]))
    for job in jobs:
        if local:
            require(direct_identity("model:11434") == meta, "model_changed")
        row = submission(arm, *job)
        write(folder / "rows" / (job[0] + ".json"), row)
        print(job[0], row["state"], row["llm_calls"], len(row["effects"]), row["elapsed_ms"],
              [c["error"] for c in row["calls"] if c["error"]], flush=True)
    require((not local or direct_identity("model:11434") == meta) and freeze(arm) == frozen, "changed")
    write(folder / "completed.json", dict(count=len(jobs), unchanged=True))


if __name__ == "__main__":
    study(Path("/out"), sys.argv[1])
