"""SDD-187. Goal and observation contracts. Neither a goal nor a model reply authorizes an effect."""

from .live_mission import name, require
from .mission_order import digest

VERSION = "1.4.2"
PLAN = "mission.decompose"
REVIEW = "mission.review"
RESOLVE = "mission.resolve"
RECHECK = "mission.recheck"
OUTCOMES = {"initiative_candidate": "report_sha256"}
VERIFY = "verify.initiative"
PARAMETERS = {"order": "string", "proposal": "string"}


def closed(**fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


def vocabulary(catalog):
    labels = catalog["places"]
    require(
        type(labels) is list
        and 0 < len(labels) <= 48
        and len(labels) == len(set(labels))
        and all(name(x) and ":" not in x for x in labels),
        "invalid_places",
    )
    actions = set(catalog["actions"])
    supported = ("visit", "inspect", "search", "map")
    targets = catalog.get("actions_by_place")
    if targets is not None:
        require(
            type(targets) is dict
            and set(targets) == set(labels)
            and all(
                type(group) is list and group and set(group) <= actions.intersection(supported)
                for group in targets.values()
            ),
            "invalid_place_actions",
        )
    return (
        [
            f"{a}:{label}"
            for a in supported
            if a in actions
            for label in labels
            if targets is None or a in targets[label]
        ]
        + (["supply"] if {"pick", "place", "inspect"} <= actions else [])
        + ["home"]
    )


def validate(goals, catalog):
    allowed = vocabulary(catalog)
    require(
        type(goals) is list and 1 <= len(goals) <= 10 and all(type(g) is str and g in allowed for g in goals),
        "unsupported_or_unclear",
    )
    require(
        len(set(goals)) == len(goals) and ("home" not in goals or goals[-1] == "home"), "duplicate_or_order"
    )
    if "supply" in goals:
        require(
            any(g.startswith("inspect:") for g in goals[: goals.index("supply")]), "missing_evidence_goal"
        )
    return goals


def arguments(text, goals, catalog, task, trace, binding, *, adaptive=False):
    scope = [VERSION, text, goals, catalog, task, trace, binding]
    if adaptive:
        scope.append(RECHECK)
    return dict(order=text, proposal=digest(scope))
