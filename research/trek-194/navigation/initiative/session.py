"""SDD-187. A single writer, station-owned effects, no automatic reissue."""

from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest
from navigation.open_floor.journal import Journal

from . import policy, semantics


def run(db, key, identity, assignment, site, ask, active, *, adaptive=False):
    trace = identity["trace"]["trace_id"]
    with Journal(db) as journal:

        def update(tag, payload, transition):
            def reduce(s):
                transition(s)
                return s, {"frame": len(s["effects"])}

            journal.apply(key, trace, tag, payload, reduce)
            return journal.load(key)

        def start(old):
            require(old is None, "already_bound")
            state = policy.initial(
                assignment["order"], assignment["goals"], assignment["catalog"], initial_site
            )
            state["identity"] = identity
            return state, {"bound": True}

        initial_site = site.view()["site"]
        scope = dict(identity=identity, assignment=assignment, site=initial_site)
        if adaptive:
            scope["adaptive"] = True
        journal.apply(key, trace, "bind", scope, start)
        s = journal.load(key)
        require(s["identity"] == identity, "binding")
        while not s["done"]:
            n = len(s["effects"])
            if s["pending"]:
                receipt = site.query(s["pending"]["operation_id"])
                if receipt is None:
                    return None
            else:
                require(active(), "station_unavailable")
                require(not s["consult_pending"], "unresolved_consultation")
                revision = s["revision"]
                edit = site.edit(revision) if hasattr(site, "edit") else None
                if edit is not None:
                    s = update(f"edit/{revision}", dict(edit=edit), lambda old: policy.amend(old, edit))
                    continue
                view = site.view()

                def issue(state):
                    instruction = policy.decide(state, view)
                    if instruction:
                        require(n < 1024, "step_limit")
                        kind, target = instruction
                        state["pending"] = dict(
                            operation_id=f"{key}/{n + 1}",
                            frame=n,
                            origin=state["here"],
                            kind=kind,
                            target=target,
                        )

                s = update(f"intent/{n}/{int(bool(s['transfer'] or s['refusal']))}", view, issue)
                if s["done"]:
                    break
                if s["consult_pending"]:
                    stock = [v for v in s["seen"].values() if v["label"] in s["catalog"]["items"]]

                    def check_current():
                        # Consultations are read-only. Reconcile original inspections before
                        # consulting again and before accepting any proposal for this frame.
                        require(active() and digest(site.view()) == digest(view), "stale_proposal")
                        require(not hasattr(site, "edit") or site.edit(revision) is None, "stale_proposal")
                        for effect in s["effects"]:
                            if effect["command"]["kind"] == "inspect":
                                confirmed = site.query(effect["command"]["operation_id"])
                                require(digest(confirmed) == digest(effect), "stale_inspection")
                        require(active() and digest(site.view()) == digest(view), "stale_proposal")
                        require(not hasattr(site, "edit") or site.edit(revision) is None, "stale_proposal")

                    try:
                        selection = semantics.resolve(
                            s["order"], s["readings"], stock, n, ask, catalog_items=s["catalog"]["items"],
                            adaptive=adaptive, check_current=check_current,
                        )
                        require(active() and digest(site.view()) == digest(view), "stale_proposal")
                        result = dict(transfer=selection, consult_pending=False)
                    except ValueError as exc:
                        # No speculative pickup. Only a previously requested return is permitted.
                        remaining = ["home"] if "home" in s["goals"][s["cursor"] :] else []
                        result = dict(refusal=str(exc)[:90], goals=remaining, cursor=0, consult_pending=False)
                    s = update("choice", result, lambda state: state.update(result))
                    continue
                if not active() or (hasattr(site, "edit") and site.edit(revision) is not None):
                    update(
                        f"withdrawn/{n}",
                        s["pending"],
                        lambda state: state.update(done=True, pending=None, refusal="withdrawn"),
                    )
                    raise ValueError("withdrawn")
                receipt = site.execute(dict(s["pending"]))
                # Check the owner ledger before using even a well-formed response.
                if receipt is None or digest(receipt) != digest(site.query(s["pending"]["operation_id"])):
                    return None
            try:
                s = update(f"ack/{n}", receipt, lambda old: policy.acknowledge(old, receipt))
            except (ValueError, KeyError, TypeError):
                # An unknown effect must be reconciled at this exact operation.
                return None
        require(not s["held"], "unresolved_custody")
        return {k: s[k] for k in ("effects", "here", "revision", "transfer", "goals", "refusal", "energy")}
