"""Read-only, version-bound pairs of native array tools and direct workflows.

The bootstrap may supply one trusted reader at startup. There is no import
path, author-supplied callback, register command or publisher on the wire.
"""
import os
import re

from edge_contracts import skill_workflow
from edge_contracts.errors import Refused
from . import derived_tools, series_tools

reader = None


class Catalog(dict):
    """Carry the skills with the exact capability snapshot used by this plan."""

    def __init__(self, caps, revision=None, skills=()):
        super().__init__(caps)
        self.skills = tuple(skills)
        self.release = dict(revision=revision, count=len(skills),
                            state="unavailable" if revision is None else "active" if skills else "empty")


def extend(caps):
    if reader is None:
        return caps
    # A pinned site policy and restricted workstations require separate
    # commissioning. Never add declarations outside their allow-lists.
    from . import skill_workflows
    if not skill_workflows.enabled() or any(os.getenv(name) for name in (
            "EDGE_SITE_POLICY_PATH", "EDGE_FEEDBACK_POLICY", "EDGE_AUTONOMOUS_READ_POLICY")):
        return Catalog(caps)
    try:
        revision, pairs = reader()
        if ((revision != "absent" and not re.fullmatch("[a-f0-9]{64}", revision))
                or len(pairs) > 32 or (revision == "absent" and pairs)):
            raise ValueError("bad snapshot")
        base, _ = skill_workflows.load_skills(_for_routing=True)
        ids = {item["id"] for item in base}
        phrases = {item["description"].casefold() for item in caps.values() if "derived" in item}
        tools = {}
        skills = []
        for pair in pairs:
            skill = skill_workflow.validate_skill(pair["skill"], source_name="managed_series")
            cap = derived_tools.capability(pair["plugin"])
            name = cap["id"]
            phrase = cap["description"].casefold()
            if (cap["derived"]["schema_version"] != 2 or skill["workflow_kind"] != "direct_workflow"
                    or skill["atomic_tools"] != [name] or skill["name"] != cap["description"]
                    or name in caps or name in tools or phrase in phrases or skill["id"] in ids):
                raise ValueError("unavailable pair")
            ids.add(skill["id"])
            phrases.add(phrase)
            # A rollback produces a new revision even when it restores the
            # exact same bytes. Old plans and explicit grants must not revive.
            cap["definition_version"] = cap["version"]
            cap["version"] = skill_workflow.canonical_digest([revision, cap["version"]])
            cap["managed_revision"] = revision
            skill["digest"] = skill_workflow.canonical_digest([revision, skill["digest"]])
            skill["managed_revision"] = revision
            tools[name] = cap
            skills.append(skill)
        return Catalog({**caps, **tools}, revision, skills)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, Refused):
        # A broken release must not take the base catalog down or reuse a
        # previously cached generation. Never echo paths or sample values.
        return Catalog(caps)


def resolve(invocation, skill, caps, index):
    """This branch is only reachable for host-marked, verified series pairs."""
    params = invocation["params"]
    if invocation.get("digest") != skill["digest"]:
        raise ValueError("skill.invocation_changed")
    try:
        series_tools.values_from(params)
    except ValueError as exc:
        raise ValueError("skill.invalid_parameters") from exc
    text = skill["name"] + " " + params["series"]
    cap = caps.get(skill["atomic_tools"][0], {})
    if (not cap.get("managed_revision") or cap["managed_revision"] != skill["managed_revision"]
            or cap.get("effect") != "read" or "endpoint" in cap):
        raise ValueError("skill.invocation_unavailable")
    matches = [result for item in index.direct
               if (result := skill_workflow.match_direct_skill(text, None, [item]))]
    if (len(matches) != 1 or matches[0]["skill"]["digest"] != skill["digest"]
            or index.family_matches(text) or matches[0]["steps"] != [{"tool":cap["id"], "args":params}]):
        raise ValueError("skill.invocation_ambiguous")
    return text, matches[0]


def reconcile(original, admitted):
    """A host claim must not turn a managed skill into a route to another tool."""
    if not isinstance(original, Catalog):
        return admitted
    tools = {s["atomic_tools"][0] for s in original.skills}
    if any(admitted.get(k) != original[k] for k in tools):
        return Catalog({k:v for k,v in admitted.items() if k not in tools})
    return Catalog(admitted, original.release["revision"], original.skills)
