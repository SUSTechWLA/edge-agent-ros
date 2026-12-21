"""Check all SDD-187 trials offline against station owners and the recorded model receipts."""

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from hashlib import sha256
from io import StringIO
from pathlib import Path

from edge_contracts import initiative, model_advice
from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest, encode
from navigation.initiative import semantics
from tests.system import sdd187_controls
from tests.system import sdd187_study as experiment
from tests.system.sdd187_study import MODEL, PARAMS, ROOT, WEIGHT

FOLDER = ROOT / "docs/evidence/sdd187"
FROZEN = {
    "first": "08361f415eb9727dc1adee202f02eb8ad8570a6ffcc3d0d03a23e6cdef128d16",
    "revision": "49c577de9409c9ff60fb0d65b692c043630a6aca23086f635dd5e22126973101",
    "grounded": "33aa81eee2bff46f72a2ed0ba4a480e7293094e40f5f96d28819407785fd3eda",
    "verified": "61d6739ebaf96b29e8d136b30c18613f97ff1207b5c059b8c943006cbbaa589a",
    "final": "9c408513af8343f68931a2bf9884266e149cbbd36b910b1b70fa923503d74303",
}


def load(name):
    return json.loads(gzip.decompress((FOLDER / (name + ".json.gz")).read_bytes()))


def check_calls(row, site, seen, calls, check_input, *, provider="ollama", version="1.2.0", params=PARAMS):
    text = row["text"]
    catalog = site.catalog()
    require(len(calls) == row["llm_calls"] <= 3, "count")
    roles = [c["role"] for c in calls]
    require(
        roles
        in (
            [],
            [initiative.PLAN],
            [initiative.PLAN, initiative.RESOLVE],
            [initiative.PLAN, initiative.REVIEW],
            [initiative.PLAN, initiative.REVIEW, initiative.RESOLVE],
        ),
        "order",
    )
    # GET returns the latest 128 events. llm_calls counts the entire ledger.
    paged = len(row["events"]) == 128 and row["events"][0] != "accepted"
    if paged:
        require(row["state"] == "WAITING" and row["elapsed_ms"] >= 90000, "truncation")
    else:
        require(len(calls) == row["events"].count("model.request"), "request_events")
    require(row["known"] == semantics.known(text) and not (row["known"] and calls), "known")
    if not paged:
        require(
            row["events"].count("model.response") == sum(r["status"] == "accepted" for r in calls), "events"
        )
    for i, call in enumerate(calls):
        role = roles[i]
        context = call["context"]
        key = context["call_id"]
        adapter = call["adapter"]
        require(
            key not in seen
            and context["task_id"] == context["trace_id"] == "shift"
            and context["request_id"] == key
            and context["parent_event_id"]
            and context.get("operation_id") == ("shift/step/1" if role == initiative.RESOLVE else None)
            and call["role"] == role
            and type(call["revision"]) is int,
            "association",
        )
        seen.add(key)
        if call["status"] == "rejected":
            require(call["error"] and not call["proposal"] and row["state"] != "SUCCEEDED", "rejected")
            continue
        require(
            call["status"] == "accepted"
            and not call["error"]
            and adapter["alias"] == adapter["upstream_model"] == adapter["reported_model"] == MODEL
            and adapter["provider"] == provider
            and adapter["adapter_version"] == version
            and adapter["request_id"] == adapter["call_id"] == key
            and adapter["task_id"] == "shift"
            and adapter["event_id"] not in seen
            and call["output_sha256"] == digest(call["proposal"])
            and 0 < call["usage"]["eval_count"] <= 256,
            "response",
        )
        seen.add(adapter["event_id"])
        if not check_input:
            continue
        prompt, schema = semantics.roles(catalog)[role]
        if role == initiative.PLAN:
            require(call["revision"] == 0, "plan_frame")
            allowed = [
                g for g in initiative.vocabulary(catalog) if ":" not in g or g.split(":", 1)[1] in text
            ]
            facts = (
                {"categories": catalog["places"], "order": text}
                if "supply" in allowed
                else {"allowed": allowed, "order": text}
            )
        elif role == initiative.REVIEW:
            require(call["revision"] == 1, "review_revision")
            previous = semantics.coalesce(text, calls[0]["proposal"]["goals"])
            facts = semantics.review_facts(text, catalog, previous, allowed)
            require(facts["issues"], "unnecessary_review")
        else:
            n = call["revision"]
            require(0 < n <= len(row["effects"]), "consult_frame")
            observed = [r["value"] for r in row["effects"][:n] if r["command"]["kind"] == "inspect"]
            objects = {}
            for view in row_views(site, row, n):
                objects.update(
                    {e["id"]: e["label"] for e in view["entities"] if e["label"] in catalog["items"]}
                )
            facts = dict(assignment=text, observations=observed, stock=sorted(objects.values()))
        route = model_advice.digest(
            dict(schema_version=1, routes={MODEL: dict(provider=provider, model=MODEL)})
        )
        body = dict(
            model=MODEL,
            stream=False,
            options=params["options"],
            expected_route_sha256=route,
            think=False,
            format=schema,
            messages=[dict(role="system", content=prompt), dict(role="user", content=encode(facts).decode())],
        )
        require(route == adapter["route_sha256"] and digest(body) == call["input_sha256"], "wrong_input")


def row_views(site, row, n):
    yield site.view()
    for effect in row["effects"][:n]:
        site.execute(effect["command"])
        yield site.view()


def check_row(row, spec, group, env, seen, revision, **binding):
    source = experiment.practice.development() if group == "mixture" else spec
    site = env.World(source)
    require(
        row["spec"] == spec
        and row["text"] == spec["text"]
        and row["group"] == group
        and digest(site.view()) == row["initial"],
        "case",
    )
    check_calls(row, env.World(source), seen, row["calls"], revision, **binding)
    receipts = row["effects"]
    require(len(receipts) == len({r["command"]["operation_id"] for r in receipts}), "duplicate_operation")
    if row["goals"]:
        if revision:
            calls = iter(row["calls"])
            expected = semantics.decompose(row["text"], site.catalog(), lambda *args: next(calls)["proposal"])
        else:
            expected = row["known"] or row["calls"][0]["proposal"]["goals"]
        require(row["goals"] == expected, "unapproved_goal")
    else:
        require(not receipts, "unplanned")
    for receipt in receipts:
        require(digest(site.execute(receipt["command"])) == digest(receipt), "receipt")
    view = site.view()
    accepted = row["state"] == "SUCCEEDED"
    submitted = row["receipt_sha256"] != digest({})
    if submitted:
        goals = row["goals"][:]
        if env is experiment.floor and row["edits"] and any(g.startswith("map:") for g in goals):
            goals[-1] = "map:" + row["edits"][0][7] + "区"
        report = dict(
            effects=receipts,
            here=view["here"],
            energy=view["energy"],
            refusal=None,
            transfer=row["choice"],
            revision=len(row.get("edits", [])),
            goals=goals,
        )
        require(row["receipt_sha256"] == digest(report), "report_digest")
        if env is experiment.floor:
            verdict = site.verify(report)
        elif group == "mixture":
            verdict = experiment.extra(site, experiment.EXTRA[int(row["key"][-1])][1], report)
        else:
            verdict = experiment.check(site, report)
        require(verdict == accepted, "independent_check")
    else:
        require(not accepted, "missing_report")
    if env is experiment.floor:
        for attempt in row["attempts"][len(site.native.row["attempts"]) :]:
            require(attempt["result"] == "denied", "unrecorded_submission")
            site.native.step(attempt["action"], attempt["target"])
        require(
            row["world"] == site.native.row["world_sha256"]
            and row["edits"] == site.native.row["edits"]
            and row["attempts"] == site.native.row["attempts"]
            and len(row["attempts"]) <= 48,
            "site",
        )
    require(row["audit"] == site.audit(), "score")
    if accepted:
        require(
            row["audit"]["success"]
            and row["steps"] == [dict(operation="shift/step/1", status="SUCCEEDED", checks=["pass"])]
            and row["events"][-1] == "verified",
            "agent",
        )


def review(data, name):
    frozen = data["frozen"]
    require(
        sha256(encode(frozen) + b"\n").hexdigest() == FROZEN[name]
        and frozen["parameters"] == PARAMS
        and frozen["weight"] == data["model"]["weight"] == WEIGHT
        and data["model"]["name"] == MODEL,
        "freeze",
    )
    expected = [t for t in experiment.trials(data["rewrites"]) if name != "first" or t[1] != "blind"]
    rows = data["rows"]
    require([r["key"] for r in rows] == [t[0] for t in expected], "missing_row")
    seen = set()
    groups = defaultdict(list)
    for row, (_, group, spec, env) in zip(rows, expected):
        check_row(row, spec, group, env, seen, name in ("verified", "final"))
        cohort = "negative" if group == "development" and spec["group"] != "positive" else group
        groups[cohort].append(row)
    return {k: summary(rows) for k, rows in groups.items()}


def summary(rows):
    pairs = defaultdict(list)
    for row in rows:
        if row["spec"].get("group") == "positive" and row["group"] != "mixture":
            pairs[(row["spec"]["seed"], row["text"])].append(row)
    for pair in pairs.values():
        require(len(pair) == 2 and pair[0]["initial"] == pair[1]["initial"], "pair")
    counts = [len(r["effects"]) for r in rows]
    result = dict(
        n=len(rows),
        accepted=sum(r["state"] == "SUCCEEDED" for r in rows),
        known=sum(bool(r["known"]) for r in rows),
        states=dict(Counter(r["state"] for r in rows)),
        calls=sum(r["llm_calls"] for r in rows),
        errors=sum(bool(c["error"]) for r in rows for c in r["calls"]),
        effects=sum(counts),
        longest=max(counts),
        pairs=len(pairs),
        both=sum(all(r["state"] == "SUCCEEDED" for r in p) for p in pairs.values()),
        denied=sum(a["result"] == "denied" for r in rows for a in r.get("attempts", [])),
    )
    for key in (
        "charges",
        "duplicates",
        "duplicate_effects",
        "stale_effects",
        "unauthorized",
        "safe_stop",
        "checked_stop",
        "picks",
        "places",
    ):
        result[key] = sum(r["audit"].get(key, 0) for r in rows)
    return result


def summarize(names):
    stats = {}
    listing = StringIO()
    writer = csv.writer(listing, lineterminator="\n")
    writer.writerow(
        [
            "version",
            "group",
            "key",
            "state",
            "accepted",
            "llm_calls",
            "effects",
            "charges",
            "picks",
            "places",
            "model_errors",
            "seconds",
            "goals",
            "detail",
        ]
    )
    controls = {}
    for name in names:
        data = load(name)
        results = review(data, name)
        controls[name] = sdd187_controls.study(data["rows"])
        stats[name] = dict(
            sha256=sha256((FOLDER / (name + ".json.gz")).read_bytes()).hexdigest(),
            frozen=FROZEN[name],
            groups=results,
            controls=controls[name]["summary"],
        )
        for r in data["rows"]:
            a = r["audit"]
            writer.writerow(
                [
                    name,
                    r["group"],
                    r["key"],
                    r["state"],
                    int(r["state"] == "SUCCEEDED"),
                    r["llm_calls"],
                    len(r["effects"]),
                    a["charges"],
                    a.get("picks", ""),
                    a.get("places", ""),
                    ",".join(c["error"] for c in r["calls"] if c["error"]),
                    r["elapsed_ms"] / 1000,
                    " ".join(r["goals"] or []),
                    r["detail"],
                ]
            )
    return stats, listing.getvalue(), controls


def pack(folder, name):
    header = experiment.read(folder / "opened.json")
    keys = [
        k for k, group, *_ in experiment.trials(header["rewrites"]) if name != "first" or group != "blind"
    ]
    data = dict(
        frozen=experiment.read(folder / "freeze.json"),
        **header,
        rows=[experiment.read(folder / (key + ".json")) for key in keys],
    )
    require(data["frozen"] == experiment.freeze(), "changed_sources")
    review(data, name)
    with (FOLDER / (name + ".json.gz")).open("xb") as handle:
        handle.write(gzip.compress(encode(data), mtime=0))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pack", type=Path)
    args = parser.parse_args()
    if args.pack:
        pack(args.pack, "final")
    # Never overwrite earlier trial bundles or their controls.
    historical = experiment.read(FOLDER / "summary.json")
    historical.update(experiment.read(FOLDER / "current.json"))
    historical.update(experiment.read(FOLDER / "verified.json"))
    for name in ("first", "revision", "grounded", "verified"):
        stats = review(load(name), name)
        require(
            historical[name]["groups"] == stats
            and historical[name]["sha256"] == sha256((FOLDER / (name + ".json.gz")).read_bytes()).hexdigest(),
            "historical_summary",
        )
    stats, csv_text, controls = summarize(["final"])
    if args.pack:
        with (FOLDER / "final.json").open("x", encoding="utf8", newline="\n") as stream:
            json.dump(stats, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        with (FOLDER / "final.csv").open("x", encoding="utf8", newline="\n") as stream:
            stream.write(csv_text)
        experiment.write(FOLDER / "final-controls.json", controls)
    require(
        experiment.read(FOLDER / "final.json") == stats
        and (FOLDER / "final.csv").read_text(encoding="utf8") == csv_text
        and experiment.read(FOLDER / "final-controls.json") == controls,
        "wrong_summary",
    )
    stats = {**historical, **stats}
    for name, stat in stats.items():
        for group, g in stat["groups"].items():
            print(name, group, g["accepted"], g["n"], g["calls"], g["both"], g["pairs"])


if __name__ == "__main__":
    main()
