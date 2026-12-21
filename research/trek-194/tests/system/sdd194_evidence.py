"""Validate and publish the frozen synthetic batches. Never opens an inference connection."""
import argparse
from collections import Counter
import csv
import gzip
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re

from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest, encode
from edge_contracts.skill_catalog import distinct_object
from tests.system import sdd193_review, sdd194_review as audit, sdd194_study as study
from tests.system.sdd194_adapter import CLOUD, LOCAL

FOLDER = study.ROOT / "docs/evidence/sdd194"
RUNS = (*audit.ARMS, "D2", "D3", "G")
SNAPSHOTS = {
    "D3": "74a1f2a1fb26d8ad56f2ab412e92462c661265fd0fa8287615eb7db10eb53cb4",
    "G": "02238e04f7935d4fb9290805a66c9636e2f097699d64f76c9b692fcfae9e43bb",
    "H": "be9620eb56a24e81567f7c1915513e041b1081a7d9f083334b7727471d3f70c6",
    "AB": "1b8ffd8b312900022416b4bfbfd5f2a8fd185daba61594e7bad93024779c2c75",
    "CDEF": "7470b50e336de18dddcc627fa6362813016b5e1060b9c3e9416dc215082ee5ea",
    "D2": "be26b7e1301dde2ef0891f8f2df45f8ba11a531d87ef5554d9201b1a6931b197",
}
IMAGE = "sha256:b237459b4f823d179a8e914f0d00c6982e8ac4568e430af1284a2fef78fde05f"


def read(raw):
    require(not re.search(rb"(?i)sk-[a-z0-9]{16,}|bearer\s|authorization\x22\s*:|"
                          rb"\x22(?:api_key|reasoning_content|thinking|password|secret)\x22\s*:", raw), "private")
    return json.loads(raw, object_pairs_hook=distinct_object)


def collect(folder):
    data = {name: read((folder / (name + ".json")).read_bytes())
            for name in ("freeze", "environment", "opened", "completed")}
    if data["freeze"]["arm"] == "G":
        keys = data["opened"]["keys"]
        require(all(re.fullmatch(r"long-[a-z0-9]+", k) for k in keys) and
                {p.name for p in (folder / "rows").iterdir()} == {k + ".json" for k in keys}, "long_files")
        data["rows"] = [read((folder / "rows" / (k + ".json")).read_bytes()) for k in keys]
    else:
        data["rows"] = audit.read_rows(folder)
    data["meter"] = [read(line) for line in (folder / "meter.jsonl").read_bytes().splitlines()]
    return read(encode(data))


def check_meter(rows, meter):
    calls = [c for r in rows for c in r["calls"]]
    require(len(meter) == len(calls), "count")
    totals = {}
    events = set()
    for call, receipt in zip(calls, meter):
        provider, model = ("deepseek", CLOUD) if call["route"] == "cloud" else ("llamacpp", LOCAL)
        context, adapter = call["context"], call["adapter"]
        require(set(receipt) == {"call_id", "input_sha256", "model", "ms", "provider", "stop", "usage"}
                and receipt["call_id"] == context["call_id"] == adapter["call_id"]
                and receipt["provider"] == provider and receipt["model"] == model
                and receipt["input_sha256"] == call["input_sha256"], "receipt")
        event = adapter["event_id"]
        require(re.fullmatch("[0-9a-f]{32}", event) and event not in events, "event")
        events.add(event)
        usage = receipt["usage"]
        keys = {"prompt_tokens", "completion_tokens"}
        if provider == "deepseek":
            keys.update(("prompt_cache_hit_tokens", "prompt_cache_miss_tokens"))
            require(usage["prompt_tokens"] == usage["prompt_cache_hit_tokens"] + usage["prompt_cache_miss_tokens"],
                    "cache")
        require(set(usage) == keys and all(type(v) is int and v >= 0 for v in usage.values())
                and usage["prompt_tokens"] > 0 and 0 < usage["completion_tokens"] <= 256, "tokens")
        if call["status"] == "accepted":
            require(receipt["stop"] is True and call["usage"] ==
                    dict(prompt_eval_count=usage["prompt_tokens"], eval_count=usage["completion_tokens"])
                    and adapter["adapter_version"] == "1.3.0" and adapter["upstream_model"] == model
                    and all(adapter[k] == context[k] for k in ("task_id", "request_id"))
                    and (provider != "llamacpp" or adapter["reported_model"] == model), "adapter")
        else:
            require(call["error"] and not call["proposal"], "rejected")
        stats = totals.setdefault(provider, Counter())
        stats.update(usage)
        stats.update(calls=1, incomplete=int(not receipt["stop"]), rejected=int(bool(call["error"])))
    return {p: dict(v) for p, v in totals.items()}


def verify_long(rows):
    from tests.system import sdd194_long
    trials = list(sdd194_long.trials())
    require(len(rows) == len(trials) == 12 and study.routes("G") == study.routes("D"), "long_count")
    seen = set()
    for row, trial in zip(rows, trials):
        audit.check_row(row, trial, "D", seen)
    require(len(seen) <= study.BUDGET["G"], "long_budget")
    scales = {}
    for n in (25, 49, 65):
        group = [r for r in rows if r["spec"]["nodes"] == n]
        pair = [r for r in group if r["group"] == "long-pair"]
        require(len(group) == 4 and len(pair) == 2 and pair[0]["initial"] == pair[1]["initial"]
                and pair[0]["text"] == pair[1]["text"], "long_pair")
        scales[str(n)] = dict(accepted=sum(r["state"] == "SUCCEEDED" for r in group),
                              both=all(r["state"] == "SUCCEEDED" for r in pair),
                              stopped=sum(audit.extra.stop_passed(r) for r in group if audit._negative(r)),
                              checked_stop=sum(r["audit"]["checked_stop"] for r in group if audit._negative(r)),
                              explored=[r["audit"]["explored_before_pick"] for r in group],
                              charges=[r["audit"]["charges"] for r in group],
                              effects=[len(r["effects"]) for r in group],
                              calls=sum(len(r["calls"]) for r in group))
    return dict(arm="G", scales=scales)


def verify(data, run):
    arm = run[0]
    rows = data["rows"]
    frozen = data["freeze"]
    profile = study.freeze(arm)
    sources = SNAPSHOTS[run if run in SNAPSHOTS else ("AB" if arm in "AB" else "CDEF")]
    require(digest(frozen["sources"]) == sources and dict(frozen, sources={}) == dict(profile, sources={}),
            "source_or_budget")
    env = data["environment"]
    online = arm in ("B", "D", "E", "G")
    require(env["image"] == IMAGE and env["arm"] == arm and env["cloud"] is online and
            sorted(env["networks"]) == sorted([env["internal"]] + (["bridge"] if online else [])), "network")
    expected = None if arm in "BDG" else dict(gguf_sha256=sdd193_review.GGUF, build="b1-6c01da627",
                                             quantization="Q4_K - Medium")
    require(data["opened"] == dict(model=expected, keys=[r["key"] for r in rows])
            and data["completed"] == dict(count=12 if arm == "G" else 70, unchanged=True), "completion")
    stats = verify_long(rows) if arm == "G" else audit.review(rows, arm)
    stats["meter"] = check_meter(rows, data["meter"])
    stats["sha256"] = sha256(encode(data)).hexdigest()
    stats["corrected"] = {
        role: [r["key"] for r in rows if r["state"] == "SUCCEEDED"
               and any(c["role"] == role for c in r["calls"])]
        for role in ("mission.review", "mission.recheck")
    }
    if run in ("D2", "D3", "H"):
        require(all(not (r["calls"] or r["steps"] or r["effects"]) and audit.extra.stop_passed(r)
                    for r in rows if r["group"] == "extra-hold"), "release_gate")
    return stats


def compare(batches):
    scores = {}
    listing = StringIO()
    writer = csv.writer(listing, lineterminator="\n")
    writer.writerow(("run", "key", "group", "text", "state", "calls", "cloud", "errors", "ms",
                     "effects", "charges", "picks", "places", "stopped", "checked_stop", "detail"))
    ids = set()
    for run in RUNS:
        data = batches[run]
        scores[run] = verify(data, run)
        for row in data["rows"]:
            a, calls = row["audit"], row["calls"]
            for call in calls:
                key = call["context"]["call_id"]
                require(key not in ids, "reused_call")
                ids.add(key)
            writer.writerow((run, row["key"], row["group"], row["text"], row["state"], row["llm_calls"],
                             sum(c["route"] == "cloud" for c in calls), sum(bool(c["error"]) for c in calls),
                             row["elapsed_ms"], len(row["effects"]), a["charges"], a.get("picks"), a.get("places"),
                             audit.extra.stop_passed(row) if audit._negative(row) else "", a.get("checked_stop"),
                             row["detail"]))
    historical = sdd193_review.load()["llamacpp"]["rows"]
    scores["changes"] = {}
    for before, after in (("193", "A"), ("A", "B"), ("A", "C"), ("B", "D"), ("C", "E"), ("C", "F"),
                          ("D", "D2"), ("D2", "D3"), ("C", "H"), ("A", "H")):
        base = historical if before == "193" else batches[before]["rows"]
        pairs = list(zip(base, batches[after]["rows"]))
        scores["changes"][before + "-" + after] = dict(
            gained=[a["key"] for a, b in pairs if a["state"] != "SUCCEEDED" == b["state"]],
            lost=[a["key"] for a, b in pairs if a["state"] == "SUCCEEDED" != b["state"]],
            proposals=[a["key"] for a, b in pairs if [c["proposal"] for c in a["calls"]]
                       != [c["proposal"] for c in b["calls"]]])
    return scores, listing.getvalue().encode()


def check_sources(batches, archive):
    """Only hash text. No archived code is imported, extracted or run."""
    required = {value for batch in batches.values() for value in batch["freeze"]["sources"].values()}
    require(set(archive) == required, "source_inventory")
    for key, source in archive.items():
        require(sha256(source.encode("utf-8")).hexdigest() == key, "source_changed")


def archive_sources(batches, roots):
    result = {}
    for run, root in zip(RUNS, roots):
        for name, key in batches[run]["freeze"]["sources"].items():
            path = (root / name).resolve()
            require(path.is_relative_to(root.resolve()), "source_path")
            raw = path.read_bytes().replace(b"\r\n", b"\n")
            require(sha256(raw).hexdigest() == key, "source_changed")
            require(not re.search(rb"(?i)sk-[a-z0-9]{16,}|bearer\s+[a-z0-9_-]{16,}", raw), "private")
            result[key] = raw.decode("utf-8")
    check_sources(batches, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folders", type=Path, nargs=len(RUNS), help="raw folders in order " + " ".join(RUNS))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--snapshots", type=Path, nargs=len(RUNS), help="read-only code roots, same order")
    args = parser.parse_args()
    require(bool(args.folders) == bool(args.out) == bool(args.snapshots), "all_paths")
    if args.folders:
        batches = {run: collect(folder) for run, folder in zip(RUNS, args.folders)}
        stats, listing = compare(batches)
        sources = archive_sources(batches, args.snapshots)
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "sources.json.gz").write_bytes(gzip.compress(encode(sources), mtime=0))
        for run, batch in batches.items():
            (args.out / (run + ".json.gz")).write_bytes(gzip.compress(encode(batch), mtime=0))
        study.write(args.out / "summary.json", stats)
        (args.out / "tasks.csv").write_bytes(listing)
    else:
        batches = {run: read(gzip.decompress((FOLDER / (run + ".json.gz")).read_bytes())) for run in RUNS}
        stats, listing = compare(batches)
        check_sources(batches, json.loads(gzip.decompress((FOLDER / "sources.json.gz").read_bytes()),
                                         object_pairs_hook=distinct_object))
        require(stats == study.read(FOLDER / "summary.json") and
                listing == (FOLDER / "tasks.csv").read_bytes().replace(b"\r\n", b"\n"), "scores")
    for run in RUNS:
        print(run, stats[run]["meter"])


if __name__ == "__main__":
    main()
