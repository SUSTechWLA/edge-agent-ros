"""SDD-177 optional site catalogue. No actuation. Do not replace a running catalogue."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit

from agent import planning, skill_workflows
from edge_contracts.descriptor import SEMVER, binding
from edge_contracts.errors import Refused, failure

BASE = Path(__file__).resolve().parents[2] / "skills"
NAME = "semantic-navigation.skill.json"
VERSION = "2.0.1"
RULE = "nav.english_catalogue_place"
TOOL = "navigate_survey_place"
# Public V1 descriptor binding of capabilities/hardware-autonomy/tools/navigate-survey-place.json.
# A different site supplies its own independently provisioned binding, never one from request text.
DEFAULT_TOOL_BINDING = "7113f1f1c58fad9de1468b1a86052dbaf580ca27bb1f83052b85662f4a5919d6"
RESERVED = set(("a an the go get come stop wait then no don't do not or never except unless but and instead "
                "until after before when while if it there these this here that those anywhere somewhere "
                "now later whoever anyone someone something to through behind around into next near toward "
                "towards you me my your their our his her its please any every either neither another "
                "report fetch pick bring carry turn find inspect take check walk drive move return").split())


def catalogue(lines):
    places = []
    for line in lines:
        if not isinstance(line, str) or not re.fullmatch(r"[a-z]{2,24}(?: [a-z]{2,24}){0,3}", line):
            raise ValueError("expected a lowercase ASCII alias of one to four words")
        if RESERVED.intersection(line.split()) or len(line) > 64 or line in places:
            raise ValueError("reserved, oversized or duplicate alias")
        places.append(line)
    if not 1 <= len(places) <= 256:
        raise ValueError("expected 1 to 256 known aliases")
    return tuple(sorted(places))


def build(target, names):
    """Materialize an isolated snapshot with a bounded English rule in the original Skill."""
    places = catalogue(names)
    original, errors = skill_workflows.load_skills(directory=BASE)
    if errors or not original:
        raise ValueError("base catalogue unavailable")
    nav = json.loads((BASE / NAME).read_bytes())
    direct = [p for p in nav["patterns"] if p["rule"] == "nav.english_place"]
    if nav["version"] != "1.6.0" or len(direct) != 1 or direct[0]["tool"] != TOOL:
        raise ValueError("unsupported base Skill")
    allowed = "|".join(re.escape(p) for p in places)
    verbs = r"(?:(?:go|come|walk|move|navigate|head|drive|proceed|get|return) to|visit|make your way to)"
    direct[0].update(rule=RULE, mode="fullmatch",
                     regex=rf"^(?:please )?{verbs} (?:the )?(?P<place>{allowed})(?: please)?$")
    nav.update(version=VERSION, description="Registered English destinations and existing Chinese routes.")
    target = Path(target)
    target.mkdir(parents=True, exist_ok=False)
    for file in BASE.glob("*.skill.json"):
        if file.name != NAME:
            shutil.copyfile(file, target / file.name)
    (target / NAME).write_bytes(json.dumps(nav, ensure_ascii=False, indent=2).encode() + b"\n")
    skills, errors = skill_workflows.load_skills(directory=target)
    if errors or {s["id"] for s in skills} != {s["id"] for s in original}:
        raise ValueError("incomplete catalogue")
    return next(s["digest"] for s in skills if s["id"] == nav["id"])


def _tool(caps, expected_binding):
    """Require the site-approved V1 tool and separate admission flags at both boundaries."""
    cap = caps.get(TOOL) if isinstance(caps, dict) else None
    if (not isinstance(cap, dict) or cap.get("draining", False) is not False
            or any(cap.get(flag, True) is not True for flag in ("ready", "available", "enabled"))
            or cap.get("status", "ready") not in ("ready", "available", "registered")
            or cap.get("availability", "available") not in ("available", "registered")
            or cap.get("lifecycle", "legacy") not in ("legacy", "active", "ready")
            or cap.get("health", "unknown") not in ("unknown", "healthy", "ready")):
        raise failure(Refused, "Navigation tool unavailable.", "site.tool_unavailable", "english_navigation")
    if (cap.get("id") != TOOL or cap.get("effect") != "idempotent"
            or cap.get("parameters") != {"place": "string"} or cap.get("outcomes") != {"arrival": "observed_xy"}
            or not isinstance(cap.get("version"), str) or not SEMVER.fullmatch(cap["version"])
            or not isinstance(cap.get("endpoint"), str) or not cap["endpoint"].isprintable()
            or cap.get("verbatim_argument", False) is not False or "_physical" in cap or "_soft" in cap
            or not isinstance(expected_binding, str) or not re.fullmatch("[0-9a-f]{64}", expected_binding)):
        raise failure(Refused, "Unexpected navigation contract.", "site.tool_contract", "english_navigation")
    try:
        url = urlsplit(cap["endpoint"])
        valid = (url.scheme in ("http", "https") and url.hostname and url.port != 0
                 and url.username is None and url.password is None and not url.fragment
                 and binding(cap) == expected_binding)
    except (TypeError, ValueError, RecursionError):
        valid = False
    if not valid:
        raise failure(Refused, "Navigation tool binding changed.", "site.tool_binding", "english_navigation")
    return cap


def propose(text, caps, expected_digest, *, trace=None, expected_binding=DEFAULT_TOOL_BINDING):
    """Fail closed at this named-place-only consumer, before any model or dispatcher."""
    if not isinstance(text, str) or not text.isascii() or not text.isprintable() or not 1 <= len(text) <= 160:
        raise failure(Refused, "Expected one short English request.", "site.request_format", "english_navigation")
    cap = deepcopy(_tool(caps, expected_binding))
    snapshot = {**caps, TOOL: cap}
    skills, errors = skill_workflows.load_skills()
    if errors or not skill_workflows.enabled():
        raise failure(Refused, "Unavailable Skill snapshot.", "site.snapshot", "english_navigation")
    hit = skill_workflows.match_direct_request(text, snapshot, skills=skills)
    if not hit or hit["skill"]["rule"] != RULE:
        raise failure(Refused, "Supply one registered destination.", "site.one_destination", "english_navigation")
    if (hit["skill"]["digest"] != expected_digest or hit["skill"]["version"] != VERSION
            or hit["skill"]["id"] != "semantic_navigation" or len(hit["steps"]) != 1
            or hit["steps"][0]["tool"] != TOOL):
        raise failure(Refused, "Mismatched Skill.", "site.binding", "english_navigation")
    # Capture the intended site before the Agent or its tracing callback can observe the match.
    target = deepcopy(hit["steps"][0]["args"])
    identity = deepcopy(hit["skill"])
    provider, steps = planning.plan(text, snapshot, use_skills=True, direct_match=hit, trace=trace)
    skill_workflows.revalidate_direct(text, snapshot, hit)
    active = _tool(caps, expected_binding)
    if (provider != f"skill/semantic_navigation@{VERSION}" or not isinstance(steps, list)
            or len(steps) != 1 or not isinstance(steps[0], dict)
            or steps[0].get("tool") != TOOL or steps[0].get("args") != target
            or steps[0].get("status") != "PENDING" or "operation_id" in steps[0]
            or steps[0].get("version") != active["version"] or steps[0].get("binding") != expected_binding
            or steps[0].get("skill") != identity):
        raise failure(Refused, "Unexpected navigation plan.", "site.plan_changed", "english_navigation")
    return provider, steps


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("names", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    print(build(args.output, args.names.read_text(encoding="utf-8").splitlines()))
