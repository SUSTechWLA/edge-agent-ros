"""SDD-165. Runner and offline replay of event-level evidence."""
from __future__ import annotations

import argparse
from hashlib import sha256
from importlib.metadata import distributions
from itertools import product
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

from .component import CASES, CRASH, METHODS, MODES, dump, queue_probe, read, replay_probe

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SOURCES = {
    "ura": ("Open-RUA/uni-robot-agent", "69707e71365e935971015fe293f43637ddd0a713",
            "uni_robot_agent/execution/scheduler.py",
            "7bd09fec81415f5b2d3cfe5cfa9833f9f7fcb4a731a941c96fb73047b71d0e2f",
            "f6cc22f5caa5483c747d6b3890c659d07be92c28644d8f4432db7593426dfd84"),
    "phy": ("PhyAgentOS/PhyAgentOS-core", "35d9c6de1b5208533a969dcce0ae763a86561c0c",
            "PhyAgentOS/forge/task.py",
            "1909c6b25406b1c3c8af5605bc5c4e28152723705f5d832e02a2a10b895b367b",
            "da8470824d766a8bb7a66827480d34700c662b62a965ab0d1a9e803ee5ef5303"),
}
VERSION = "sdd165.v1"
MATRIX = tuple(product(METHODS, CASES, MODES))


def check(ok, name):
    if not ok:
        raise ValueError(name)


def expected_sources():
    return {key: dict(repository=name, commit=rev, file=path, sha256=digest,
                      license="MIT", license_sha256=license_digest)
            for key, (name, rev, path, digest, license_digest) in SOURCES.items()}


def local_sources():
    paths = [ROOT / "navigation/open_floor/journal.py", *sorted(HERE.glob("*.py"))]
    return {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in paths}


def verify_upstream(src):
    deps = {dist.name: dist.version for dist in distributions(path=[str(src / "deps")])}
    check({"pydantic", "pydantic-settings", "loguru"} <= set(map(str.lower, deps)), "dependencies")
    for key, (_, rev, filename, digest, license_digest) in SOURCES.items():
        folder = src / key
        for command, expected in [(["rev-parse", "HEAD"], rev),
                                  (["status", "--porcelain", "--untracked-files=all"], "")]:
            actual = subprocess.check_output(["git", "-C", str(folder), *command], text=True).strip()
            check(actual == expected, f"{key} source checkout")
        for path, target in [(filename, digest), ("LICENSE", license_digest)]:
            check(sha256((folder / path).read_bytes()).hexdigest() == target, f"{key} {path}")
    return deps


def witness(src, folder, method, case, mode):
    folder.mkdir()
    args = [sys.executable, "-E", "-s", "-B", "-m", "tests.system.tro_rua.component",
            str(src), str(folder), method, case, mode]
    proc = subprocess.run([*args, "initial"], cwd=ROOT, capture_output=True, timeout=30)
    initial = proc.returncode
    if initial == CRASH and case != "live":
        proc = subprocess.run([*args, "resume"], cwd=ROOT, capture_output=True, timeout=30)
    if proc.returncode:
        raise RuntimeError(f"{method} {case} {mode} {proc.stderr!r}")
    events = [json.loads(s) for s in (folder / "world.jsonl").read_text().splitlines()]
    return dict(method=method, case=case, mode=mode, initial=initial, result=json.loads(proc.stdout),
                events=events, index=read(folder / "client.json") if mode == "index" else None)


def run(src, out):
    check(not out.exists(), "refuse_overwrite")
    manifest = dict(version=VERSION, upstream=expected_sources(), packages=verify_upstream(src),
                    local=local_sources(), python=platform.python_version(), os=platform.system())
    out.mkdir(parents=True)
    dump(out / "manifest.json", manifest)
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        dump(out / "queue.json", queue_probe(src))
        dump(out / "replay.json", replay_probe(home))
        for method, case, mode in MATRIX:
            name = "-".join((method, case, mode))
            row = witness(src, home / name, method, case, mode)
            dump(out / (name + ".json"), row)
    check(manifest["local"] == local_sources() and manifest["packages"] == verify_upstream(src),
          "source_changed")
    files = {p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(out.glob("*.json"))}
    dump(out / "hashes.json", files)


def inspect_row(row):
    method, case, mode = row["method"], row["case"], row["mode"]
    events, result = row["events"], row["result"]
    check((method, case, mode) in MATRIX, "case")
    check(row["initial"] == (0 if case == "live" else CRASH), "exit")
    check(result["resumed"] is (case != "live"), "resume")
    check(result["source"] == mode and result["key"], "source")
    attempt = events[0]
    op = attempt["operation_id"]
    check(op and attempt == dict(kind="attempt", operation_id=op, target="west-17", task_id="inspection",
                                trace_id="trace1", request_id="r1"), "attempt")
    check(row["index"] == ({k: v for k, v in attempt.items() if k != "kind"}
                           if mode == "index" else None), "index")
    for key in ("argument", "handle"):
        check(result[key] in (op, None), "identity")
    key = {"arguments": result["argument"], "index": op, "handle": result["handle"]}[mode]
    check(result["lookup"] == key, "lookup_source")
    kinds = ["attempt"]
    effect = case != "unknown"
    if effect:
        kinds.append("effect")
        check(events[1] == dict(kind="effect", operation_id=op, target="west-17"), "effect")
    if case in ("saved", "offline"):
        kinds.append("acknowledged")
    expected = None
    if key:
        kinds.append("query")
        if case not in ("offline", "unknown"):
            expected = dict(invocation_id=op, phase="succeeded")
        check(events[-1] == dict(kind="query", operation_id=op, receipt=expected), "query")
    check([e["kind"] for e in events] == kinds, "event_count_or_order")
    check(result["receipt"] == expected, "receipt")
    return {"method": method, "case": case, "mode": mode, "local": result["status"],
            "effect": int(effect), "handle": int(bool(result["handle"])),
            "query": int(bool(key)), "confirmed": int(expected is not None)}


def review(out):
    manifest = read(out / "manifest.json")
    check(manifest["version"] == VERSION and manifest["upstream"] == expected_sources(), "version")
    check(manifest["local"] == local_sources(), "source identity")
    files = read(out / "hashes.json")
    expected = {"-".join(key) + ".json" for key in MATRIX} | {"manifest.json", "queue.json", "replay.json"}
    check(set(files) == expected and {p.name for p in out.iterdir()} == expected | {"hashes.json"}, "inventory")
    for name, digest in files.items():
        check(sha256((out / name).read_bytes()).hexdigest() == digest, "digest")
    queue, replay = read(out / "queue.json"), read(out / "replay.json")
    check(queue["calls"] == ["base", "west"] and queue["queued_cancel"] is True
          and queue["active_cancel"] is False and queue["cancelled"]["no_execution"]
          and queue["states"] == ["succeeded", "cancelled", "succeeded"] and queue["unfinished"] == [], "queue")
    check(replay["revisions"] == [1, 2] and replay["current"] == {"revision": 2}
          and replay["first"] == replay["replay"] == {"operation_id": "step-1"}
          and replay["conflict"] == "journal_request_conflict" and len(replay["events"]) == 2
          and replay["events"][1]["parent_event_id"] == replay["events"][0]["event_id"], "replay")
    table = []
    for key in MATRIX:
        row = read(out / ("-".join(key) + ".json"))
        check((row["method"], row["case"], row["mode"]) == key, "identity")
        table.append(inspect_row(row))
    return {"version": VERSION, "scope": "component_receipt_lookup_only",
            "manifest": manifest, "rows": table, "queue": queue, "replay": replay,
            "hashes_sha256": sha256((out / "hashes.json").read_bytes()).hexdigest()}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("run", "review"))
    cli.add_argument("folder", type=Path)
    cli.add_argument("--src", default=ROOT / ".ci-results/tro-rua", type=Path)
    cli.add_argument("--summary", type=Path)
    args = cli.parse_args()
    if args.action == "run":
        run(args.src.resolve(), args.folder.resolve())
    report = review(args.folder)
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        dump(args.summary, report)
    for mode in MODES:
        for method in METHODS:
            group = [r for r in report["rows"] if r["mode"] == mode and r["method"] == method]
            print(mode, method, {r["case"]: r["confirmed"] for r in group})


if __name__ == "__main__":
    main()
