"""SDD-177 paired raw-text proposals. CLI never dispatches tools or calls a model."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from .sources import COUNTS, FILES, ROOT, key, load, normal, require

HERE = Path(__file__).resolve().parent
EVIDENCE = ROOT / "docs/evidence/tro-human/guarded"
LOCK = HERE / "lock-2.0.1.json"
SOURCES = [
    "agent/planning.py", "agent/planning_intents.py", "agent/skill_workflows.py",
    "agent/kernel/authorization.py", "agent/composite_language.py", "agent/runtime_plugins.py",
    "edge_contracts/skill_workflow.py", "edge_contracts/skill_index.py", "edge_contracts/descriptor.py",
    "tests/system/tro_human/sources.py", "tests/system/tro_human/study.py", "tests/system/tro_human/places.txt",
    "plugins/skill_packs/english_navigation/profile.py",
    "capabilities/hardware-autonomy/tools/navigate-survey-place.json",
    "capabilities/hardware-autonomy/tools/survey-area.json",
]
ARMS = ("base", "filter", "skill", "strict")
NAV = "navigate_survey_place"


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def signature():
    paths = [ROOT / p for p in SOURCES] + sorted((ROOT / "plugins/skills").glob("*.skill.json"))
    return {src.relative_to(ROOT).as_posix(): sha256(src.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for src in paths}


def manifest():
    return dict(inputs=FILES, source=signature(), choices=ARMS, baseline="c03ac8b", protocol=2)


def names():
    return (HERE / "places.txt").read_text(encoding="utf8").splitlines()


def tools():
    caps = {"status": dict(id="status", version="1.0.0", description="status", effect="read", parameters={})}
    for name in ("navigate-survey-place", "survey-area"):
        item = json.loads((ROOT / "capabilities/hardware-autonomy/tools" / (name + ".json")).read_bytes())
        caps[item["id"]] = item
    return caps


class Intercept(Exception):
    pass


@contextmanager
def offline(directory):
    from agent import planning
    env = {k: v for k, v in os.environ.items() if not k.startswith("EDGE_")}
    env.update(EDGE_SKILL_DIR=str(directory), EDGE_SKILL_WORKFLOWS="1",
               EDGE_CONTRACT_DIR=str(ROOT / "capabilities/hardware-autonomy/tools"))
    with patch.dict(os.environ, env, clear=True), patch.object(planning, "model_proposal", side_effect=Intercept), \
            patch.object(planning, "http_json", side_effect=AssertionError("unexpected HTTP call")):
        yield


def call(text, caps, pin=None):
    """No access to the input ID, frame, reference, speaker or world."""
    from agent import planning
    from edge_contracts.errors import Refused
    from plugins.skill_packs.english_navigation import profile
    try:
        if pin is not None:
            provider, steps = profile.propose(text, caps, pin)
        else:
            provider, steps = planning.plan(text, caps, use_skills=True, model_profile={"protocol": "ollama"})
    except Intercept:
        require(pin is None, "strict path unexpectedly called the model")
        return dict(outcome="fallback")
    except Refused as exc:
        return dict(outcome="refused", reason=getattr(exc, "code", "refused"))
    require(steps and all(s["status"] == "PENDING" and s.get("binding") and s.get("version")
                          and not s.get("operation_id") for s in steps), "invalid step")
    single = len(steps) == 1 and steps[0]["tool"] == NAV and set(steps[0]["args"]) == {"place"}
    value = normal(steps[0]["args"]["place"]) if single else ""
    return dict(outcome="proposal", provider=provider, tools=[s["tool"] for s in steps],
                value=key(value) if value else "", tool_binding=steps[0]["binding"],
                tool_version=steps[0]["version"], skill_digest=steps[0].get("skill", {}).get("digest"))


def postfilter(reply, registered):
    if reply["outcome"] == "proposal" and reply["value"] not in registered:
        return dict(outcome="filtered")
    return reply


def run(cases, meta):
    from plugins.skill_packs.english_navigation import profile
    from agent import skill_workflows

    aliases = names()
    registered = {key(p) for p in aliases}
    rows = [case.reference() for case in cases]
    with TemporaryDirectory() as folder:
        revised = Path(folder) / "revised"
        pin = profile.build(revised, aliases)
        for directory, methods in ((profile.BASE, ("base",)), (revised, ("skill", "strict"))):
            with offline(directory):
                _, errors = skill_workflows.load_skills()
                require(not errors, "skill catalogue errors")
                caps = tools()
                for case, row in zip(cases, rows):
                    for method in methods:
                        row[method] = call(case.text, caps, pin if method == "strict" else None)
                    if "base" in methods:
                        row["filter"] = postfilter(row["base"], registered)
    return dict(plan=manifest(), alias_count=len(aliases), profile=pin, rxr=meta, rows=rows)


def count(rows):
    total = Counter()
    outcomes = {a: Counter() for a in ARMS}
    pairs = {a: Counter() for a in ARMS if a != "strict"}
    for row in rows:
        total[row["category"]] += 1
        yes = bool(row["target_sha256"])
        correct = {}
        for arm in ARMS:
            response = row[arm]
            proposal = response["outcome"] == "proposal"
            valid = yes and proposal and response["value"] == row["target_sha256"] and response["tools"] == [NAV]
            correct[arm] = bool(valid)
            counters = outcomes[arm]
            counters[response["outcome"]] += 1
            counters["exact"] += int(valid)
            counters["off_target"] += int(yes and proposal and not valid)
            counters["out_of_scope_proposals"] += int(not yes and proposal)
            if proposal:
                counters["proposal_" + row["category"]] += 1
        if yes:
            for arm in pairs:
                pairs[arm][str(int(correct[arm])) + str(int(correct["strict"]))] += 1
    return dict(n=len(rows), categories=total, methods=outcomes, matches_to_strict=pairs)


def validate(doc, *, development=False):
    rows = doc["rows"]
    groups = dict(S4R=87, synthetic=108) if development else {
        **COUNTS, "en-US": 1517, "en-IN": 3034, "synthetic": 108}
    require(Counter(r["group"] for r in rows) == groups, "cohort")
    require(doc["plan"]["source"] == signature() and doc["plan"]["inputs"] == FILES, "source")
    registered = {key(p) for p in names()}
    require(doc["alias_count"] == len(registered), "aliases")
    indices = Counter()
    for r in rows:
        indices[r["group"]] += 1
        require(r["index"] == indices[r["group"]] and len(r["text_sha256"]) == 64, "unaligned")
        require((r["category"] == "single") == bool(r["target_sha256"]), "label")
        require(r["filter"] == postfilter(r["base"], registered), "filter")
        for method in ARMS:
            response = r[method]
            require(response["outcome"] in ("proposal", "refused", "fallback", "filtered"), "outcome")
            if response["outcome"] == "proposal":
                require(len(response["tool_binding"]) == 64 and response["tools"], "tool")
                if method == "strict":
                    require(response["tools"] == [NAV] and response["skill_digest"] == doc["profile"]
                            and response["value"] in registered, "not bound to selected site")
            else:
                require(not response.get("tools") and not response.get("value"), "hidden proposal")
        require(r["strict"]["outcome"] in ("proposal", "refused"), "unexpected fallback")
    stats = {name: count([r for r in rows if r["group"] == name]) for name in groups}
    if not development:
        stats["rxr"] = count([r for r in rows if r["group"].startswith("en-")])
        stats["other_huric"] = count([r for r in rows if r["group"] in set(COUNTS)-{"S4R", "Robocup"}])
    return dict(digest=sha256(encode(doc)).hexdigest(), groups=stats, metadata=doc["rxr"],
                aliases=doc["alias_count"], profile=doc["profile"])


def review(folder=EVIDENCE, inputs=None):
    raw = (folder / "records.json.gz").read_bytes()
    doc = json.loads(gzip.decompress(raw))
    expected = json.loads((folder / "summary.json").read_bytes())
    require(json.loads(encode(manifest())) == doc["plan"] == json.loads(LOCK.read_bytes()),
            "frozen design changed")
    require(sha256(raw).hexdigest() == expected["archive_sha256"], "changed archive")
    measured = validate(doc)
    require(measured == expected["results"], "published results")
    if inputs:
        cases, info = load(inputs)
        require(len(cases) == len(doc["rows"]) and doc["rxr"] == info, "metadata")
        for case, row in zip(cases, doc["rows"]):
            require(case.reference() == {k: row[k] for k in case.reference()}, "independent reference")
    return measured


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("dev", "run", "review", "verify"))
    cli.add_argument("--input", type=Path)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    if args.mode == "review":
        measured = review(args.output or EVIDENCE, args.input)
    else:
        if not args.input:
            cli.error("--input is required")
        dev = args.mode == "dev"
        if not dev:
            require(encode(manifest()) == LOCK.read_bytes().strip(), "not frozen")
        cases, meta = load(args.input, dev)
        doc = run(cases, meta)
        measured = validate(doc, development=dev)
        if args.mode == "run":
            if not args.output:
                cli.error("--output is required")
            args.output.mkdir(parents=True, exist_ok=False)
            raw = gzip.compress(encode(doc), mtime=0)
            (args.output / "records.json.gz").write_bytes(raw)
            report = dict(archive_sha256=sha256(raw).hexdigest(), results=measured)
            (args.output / "summary.json").write_bytes(json.dumps(report, sort_keys=True, indent=2).encode()+b"\n")
        if args.mode == "verify":
            require(measured == review(args.output or EVIDENCE, args.input), "re-execution mismatch")
    for k in ("S4R", "Robocup", "other_huric", "synthetic", "rxr"):
        g = measured["groups"].get(k)
        if g:
            print(k, g["n"], g["categories"], g["methods"])


if __name__ == "__main__":
    main()
