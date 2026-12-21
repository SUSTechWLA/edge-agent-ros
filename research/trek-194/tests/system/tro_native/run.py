"""SDD-175. Single local server, fresh session and task for every order."""
import argparse
import asyncio
import gzip
from hashlib import sha256
from importlib.metadata import distributions
import json
from pathlib import Path
import platform
import subprocess

from tests.system.tro_mission.run import sources as mission_sources
from .driver import identity, initialize, phy
from .site import BUDGET, SECONDS, TOKENS, VERSION, WINDOW, compact, design, require, trek

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
COMMIT = "35d9c6de1b5208533a969dcce0ae763a86561c0c"
IMAGE = "sha256:910d0d8107b538fb0894e63163eb195de0cc7aefcbc666dc62d3b18f71124592"
UPSTREAM = ("agent/loop.py", "agent/context.py", "agent/tools/base.py", "agent/tools/registry.py",
            "agent/tools/forge_tool_api.py", "forge/task.py", "providers/base.py",
            "providers/custom_provider.py", "providers/_openai_client.py", "agent/budget.py")
METHODS = ("phy", "trek", "phy_reminded")


def sources():
    return {**mission_sources(), **{(HERE/file).relative_to(ROOT).as_posix():
            sha256((HERE/file).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for file in
            ("site.py", "driver.py", "__init__.py", "run.py")}}


def preflight(src, deps):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(src), *args], text=True).strip()

    require(git("rev-parse", "HEAD") == COMMIT and not git("status", "--porcelain"), "upstream")
    docker = json.loads(subprocess.check_output(["docker", "inspect", "sdd175-local-f33645a"]))[0]
    require(docker["Image"] == IMAGE and docker["NetworkSettings"]["Ports"]["11434/tcp"]
            == [dict(HostIp="127.0.0.1", HostPort="17575")], "image_port")
    require(any(m["Destination"] == "/cache" and m.get("Name") == "edge-agent-ros_models"
                and not m["RW"] for m in docker["Mounts"]), "read_only_weight")
    return dict(upstream=COMMIT, image=IMAGE, sources=sources(),
                files={name: sha256((src/"PhyAgentOS"/name).read_bytes()).hexdigest() for name in UPSTREAM},
                packages={dist.name: dist.version for dist in distributions(path=[str(deps)])})


def save(path, content):
    with path.open("x", encoding="utf8") as file:
        file.write(compact(content))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("out", type=Path)
    cli.add_argument("--src", type=Path, default=ROOT/".ci-results/tro-rua/phy")
    cli.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-native/deps")
    args = cli.parse_args()
    base = preflight(args.src, args.deps)
    args.out.mkdir(parents=True, exist_ok=False)
    initialize(args.src.resolve(), args.deps.resolve())
    meta = dict(version=VERSION, base="f33645a74bbb9f4571492ec29105b7a8ff8928f7",
                python=platform.python_version(), os=platform.system(), design=design(),
                model=identity(), calls=BUDGET, actions=BUDGET, seconds=SECONDS, output=TOKENS,
                context=WINDOW, temperature=0, methods=METHODS, **base)
    save(args.out/"manifest.json", meta)
    probe = asyncio.run(phy(design(True)[0]))
    save(args.out/"probe.json", probe)
    print("probe", len(probe["attempts"]), probe["native"]["task"], flush=True)
    records = []
    for method in METHODS:
        for spec in design():
            row = trek(spec) if method == "trek" else asyncio.run(phy(spec, method == "phy_reminded"))
            save(args.out/(method+"-"+spec["trial_id"]+".json"), row)
            records.append(row)
            print(method, spec["trial_id"], len(row["attempts"]), len(row.get("calls", [])),
                  row["elapsed"], row["halt"], row["score"]["success"], flush=True)
    require(preflight(args.src, args.deps) == base and identity() == meta["model"], "version drift")
    data = compact(dict(meta=meta, probe=probe, records=records)).encode("utf8")
    (args.out/"records.json.gz").write_bytes(gzip.compress(data, mtime=0))


if __name__ == "__main__":
    main()
