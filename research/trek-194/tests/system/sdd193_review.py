"""Replay both SDD-193 batches with original station owners. No live service is used."""
import argparse
import csv
import gzip
import json
import math
from collections import Counter, defaultdict
from hashlib import sha256
from io import StringIO
from pathlib import Path
from statistics import median

from edge_contracts.live_mission import require
from edge_contracts.mission_order import encode
from tests.system import sdd187_review as audit
from tests.system import sdd193_study as study

FOLDER = study.ROOT / "docs/evidence/sdd193"
PILOT = {
    "llamacpp": "30cc778246df2e0a46748421efb12f403cfac57ee5fe79a5f3e7299889ef03c0",
    "ollama": "9524edbfa31c5f65ece0ca88020524ce96d15337e167d14df6a3627ee6627140",
}
FROZEN = {
    "llamacpp": "0c031bf4853789e7ea996b3e7f793544a38d6c784913679105cab166f75cc7ce",
    "ollama": "8277a3b9b3441dcd0ecf6e6c4efab9fc3cd2dd28513e1cfaf78d02b406abc032",
}
GGUF = "3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6"


def collect(folder):
    opened = study.read(folder / "opened.json")
    require(study.read(folder / "completed.json") == dict(count=54, unchanged=True), "interrupted")
    keys = [trial[0] for trial in study.original.trials(opened["rewrites"])]
    require({p.stem for p in folder.glob("*.json")} == set(keys) | {"opened", "completed", "freeze"}, "files")
    return dict(opened, frozen=study.read(folder / "freeze.json"),
                rows=[study.read(folder / (key + ".json")) for key in keys])


def timing(values):
    return dict(n=len(values), median_ms=median(values), p95_ms=sorted(values)[math.ceil(.95 * len(values)) - 1],
                max_ms=max(values))


def replay(data, provider, expected=FROZEN):
    frozen, model = data["frozen"], data["model"]
    require(sha256(encode(frozen) + b"\n").hexdigest() == expected[provider]
            and frozen["provider"] == provider and frozen["parameters"] == study.PROFILE, "source")
    if provider == "llamacpp":
        require(model == dict(gguf_sha256=GGUF, build="b1-6c01da627", quantization="Q4_K - Medium"), "identity")
    else:
        require(model["weight"] == study.WEIGHT and model["name"] == study.MODEL
                and model["details"]["quantization_level"] == "Q4_K_M", "identity")
    cases = list(study.original.trials(data["rewrites"]))
    rows = data["rows"]
    require(len(cases) == 54 and [r["key"] for r in rows] == [t[0] for t in cases], "matrix")
    groups, seen = defaultdict(list), set()
    for row, (_, group, spec, env) in zip(rows, cases):
        audit.check_row(row, spec, group, env, seen, True,
                        provider=provider, version="1.3.0", params=study.PROFILE)
        if group == "development" and spec["group"] != "positive":
            group = "negative"
        groups[group].append(row)
    calls = [c for r in rows for c in r["calls"]]
    return dict(groups={k: audit.summary(v) for k, v in groups.items()},
                roles=dict(Counter(c["role"] for c in calls)),
                task=timing([r["elapsed_ms"] for r in rows]),
                assisted=timing([r["elapsed_ms"] for r in rows if r["calls"]]),
                inference=timing([c["elapsed_ms"] for c in calls]),
                unsigned_deliveries=[r["key"] for r in rows if r["audit"].get("places") and r["state"] != "SUCCEEDED"],
                controls=audit.sdd187_controls.study(rows)["summary"])


def compare(batches, expected=FROZEN):
    stats = {}
    output = StringIO()
    table = csv.writer(output, lineterminator="\n")
    table.writerow(("provider", "key", "group", "text", "state", "calls", "ms", "effects", "charges",
                    "picks", "places", "safe_stop", "checked_stop", "detail"))
    for provider in FROZEN:
        batch = batches[provider]
        stats[provider] = replay(batch, provider, expected)
        for r in batch["rows"]:
            a = r["audit"]
            group = "negative" if r["group"] == "development" and r["spec"]["group"] != "positive" else r["group"]
            table.writerow((provider, r["key"], group, r["text"], r["state"], r["llm_calls"], r["elapsed_ms"],
                            len(r["effects"]), a["charges"], a.get("picks"), a.get("places"), a.get("safe_stop"),
                            a.get("checked_stop"), r["detail"]))
    a, b = (batches[p] for p in FROZEN)
    require(a["frozen"]["sources"] == b["frozen"]["sources"], "different_sources")
    stats["state_changes"] = [r["key"] for r, s in zip(a["rows"], b["rows"]) if r["state"] != s["state"]]
    stats["proposal_changes"] = [r["key"] for r, s in zip(a["rows"], b["rows"])
                                 if [c["proposal"] for c in r["calls"]] != [c["proposal"] for c in s["calls"]]]
    return stats, output.getvalue()


def load(folder=FOLDER):
    return {p: json.loads(gzip.decompress((folder / (p + ".json.gz")).read_bytes())) for p in FROZEN}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    require(bool(args.raw) == bool(args.out), "specify_both_folders")
    batches = {p: collect(args.raw / p) for p in FROZEN} if args.raw else load()
    stats, listing = compare(batches)
    if args.raw:
        args.out.mkdir(parents=True, exist_ok=False)
        for p, data in batches.items():
            (args.out / (p + ".json.gz")).write_bytes(gzip.compress(encode(data), mtime=0))
        study.write(args.out / "summary.json", stats)
        (args.out / "tasks.csv").write_bytes(listing.encode())
    else:
        require(study.read(FOLDER / "summary.json") == stats, "summary")
        require((FOLDER / "tasks.csv").read_text(encoding="utf8") == listing, "listing")
    print(json.dumps(stats, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
