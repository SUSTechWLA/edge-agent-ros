"""SDD-187 AC-2. Offline controls conditioned on recorded goals, never on expected answers."""
from collections import Counter, defaultdict
from copy import deepcopy

from edge_contracts.mission_order import digest
from navigation.initiative import session

GROUPS = ("unseen", "development", "blind")
METHODS = ("disabled", "fixed", "cross")


def _station(group):
    # Import the sealed extension only for an explicitly supplied group.
    if group == "unseen":
        from . import sdd190_holdout as source
    elif group == "development":
        from . import sdd190_world as source
    elif group == "blind":
        from . import sdd190_mixed as source
    else:
        raise ValueError("unknown_group")
    return source


def _fixed(facts):
    # Use the displayed order, with no goal, role, text or reference-based reordering.
    readings = facts["observations"]
    first = min(facts["stock"])
    return dict(findings=[dict(evidence=reading, item=first if i == 0 else "无需")
                          for i, reading in enumerate(readings)])


def _measure(site, status, requested=0, reason=""):
    score = site.audit()
    if score["unauthorized"]:
        status = "site_rejected"
    elif status == "finished" and not score["success"]:
        status = "not_accepted"
    return dict(status=status, reason=reason, requested=requested,
                success=status == "finished" and score["success"],
                site_rejected=bool(score["unauthorized"]), safe_stop=score["safe_stop"],
                checked_stop=score["checked_stop"], picks=score["picks"], places=score["places"],
                events=score["events"], returned=score["returned"],
                action_sha256=digest([r["command"] for r in site.receipts]))


def _policy(source, row, method):
    spec = row["spec"]
    site = source.World(spec)
    if not row["goals"]:
        return _measure(site, "no_goals")
    assignment = dict(order=spec["text"], goals=deepcopy(row["goals"]), catalog=site.catalog())
    requested = 0

    def ask(role, facts, revision):
        nonlocal requested
        requested += 1
        if method == "disabled":
            raise ValueError("choice_disabled")
        return _fixed(facts)

    identity = dict(trace=dict(trace_id="control-trace"), operation_id="control-order")
    try:
        report = session.run(":memory:", "control", identity, assignment, site, ask, lambda: True)
    except ValueError as exc:
        return _measure(site, "blocked", requested, str(exc))
    if report is None:
        return _measure(site, "pending", requested)
    if report["refusal"]:
        return _measure(site, "refused", requested, report["refusal"])
    view = site.view()
    expected = dict(effects=site.receipts, here=view["here"], energy=view["energy"], revision=0)
    if digest({k: report[k] for k in expected}) != digest(expected):
        raise ValueError("control_report_mismatch")
    return _measure(site, "finished", requested)


def _cross(source, row, partner):
    # Rebuild the source from raw commands. Captured success flags, language
    # choices, events outside effects and old audit summaries are never inputs.
    original = source.World(row["spec"])
    if not row["goals"] and row["effects"]:
        raise ValueError("effects_without_goals")
    for receipt in row["effects"]:
        if digest(original.execute(deepcopy(receipt["command"]))) != digest(receipt):
            raise ValueError("unreproducible_effect")
    prior = original.audit()["success"]
    if partner is None:
        return dict(status="unpaired", success=False, site_rejected=False, source_success=prior)
    site = source.World(partner)
    if not row["goals"]:
        return dict(_measure(site, "no_goals"), source_success=prior)
    for receipt in row["effects"]:
        try:
            site.execute(deepcopy(receipt["command"]))
        except ValueError as exc:
            return dict(_measure(site, "blocked", reason=str(exc)), source_success=prior)
    return dict(_measure(site, "finished"), source_success=prior)


def _summarize(records):
    result = dict(n=len(records), with_goals=sum(r["has_goals"] for r in records))
    for method in METHODS:
        runs = [r[method] for r in records]
        item = {key: sum(r.get(key, 0) for r in runs) for key in
                ("success", "site_rejected", "requested", "picks", "places", "safe_stop", "checked_stop")}
        item["status"] = dict(Counter(r["status"] for r in runs))
        if method == "cross":
            item["source_success"] = sum(r["source_success"] for r in runs)
            item["paired"] = sum(r["status"] != "unpaired" for r in runs)
            item["both_success"] = sum(r["source_success"] and r["success"] for r in runs)
            item["source_success_peer_rejected"] = sum(r["source_success"] and r["site_rejected"] for r in runs)
        result[method] = item
    return result


def study(rows):
    """Run each available cohort in full and keep every original denominator."""
    records, summary = [], {}
    for group in GROUPS:
        selected = [row for row in rows if row["group"] == group]
        if not selected:
            continue
        source = _station(group)
        cases = source.cases()
        if Counter(digest(row["spec"]) for row in selected) != Counter(digest(s) for s in cases):
            raise ValueError("incomplete_or_changed_cohort")
        paired = defaultdict(list)
        for spec in cases:
            paired[spec["text"], spec["seed"]].append(spec)
        batch = []
        for row in selected:
            spec = row["spec"]
            peers = [s for s in paired[spec["text"], spec["seed"]] if s["id"] != spec["id"]]
            if len(peers) > 1 or (spec["group"] == "positive" and not peers):
                raise ValueError("pair_inventory")
            peer = peers[0] if peers else None
            batch.append(dict(group=group, id=spec["id"], kind=spec["group"], has_goals=bool(row["goals"]),
                              partner=peer["id"] if peer else None,
                              disabled=_policy(source, row, "disabled"), fixed=_policy(source, row, "fixed"),
                              cross=_cross(source, row, peer)))
        summary[group] = {name: _summarize([r for r in batch if (r["kind"] == "positive") == positive])
                          for name, positive in (("positive", True), ("negative", False))}
        records.extend(batch)
    if not records:
        raise ValueError("no_station_cohorts")
    return dict(summary=summary, rows=records)
