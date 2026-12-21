"""SDD-074/105: Hot-reloadable Skill Workflow snapshots and dispatcher for Agent."""
import copy
import json
import os
import re
from pathlib import Path
from threading import Lock

if __package__:
    from . import _contract_path  # noqa: F401
else:
    import _contract_path  # noqa: F401
from edge_contracts import skill_workflow as contract
from edge_contracts import skill_family
from edge_contracts.skill_catalog import distinct_object
from edge_contracts.skill_index import SkillIndex
from agent import managed_series
from edge_contracts.errors import Refused, Unavailable, failure

DEFAULT_SKILL_DIR = Path(__file__).resolve().parents[1] / "plugins" / "skills"

_LOCK = Lock()
_CACHE = {"key": None, "index": None, "errors": []}


def enabled():
    return os.getenv("EDGE_SKILL_WORKFLOWS", "1").strip().lower() not in ("0", "false", "off", "no")


def skill_dir():
    configured = os.getenv("EDGE_SKILL_DIR")
    if configured is not None:
        return Path(configured) if configured.strip() else None
    return DEFAULT_SKILL_DIR


def _snapshot_key(directory):
    if os.getenv("EDGE_SKILL_ATOMIC_PUBLISH") == "1":
        # Immutable, uniquely named directories only. A publisher replaces
        # CURRENT atomically. Coarse filesystem timestamps are not an epoch.
        with (directory / "CURRENT").open("rb") as handle:
            raw = handle.read(129)
        name = raw.decode("ascii").strip()
        if len(raw) > 128 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", name):
            raise ValueError("skill.invalid_generation")
        target = directory / name
        if target.resolve().parent != directory.resolve() or not target.is_dir():
            raise ValueError("skill.invalid_generation")
        st = target.stat()
        return target, ("generation", name, st.st_ino, st.st_mtime_ns)
    if not directory.is_dir():
        return directory, None
    entries = []
    with os.scandir(directory) as files:
        for entry in files:
            if os.path.normcase(entry.name).endswith(".skill.json"):
                st = entry.stat()
                entries.append((entry.name, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size))
    return directory, tuple(sorted(entries))


def site_policy_path():
    configured = os.getenv("EDGE_SITE_POLICY_PATH")
    return Path(configured) if configured and configured.strip() else None


def _snapshot(directory, overlay):
    policy_file = site_policy_path() if overlay is None else None
    if policy_file is not None:
        overlay = json.loads(policy_file.read_bytes().decode("utf-8"), object_pairs_hook=distinct_object)
        if not isinstance(overlay, dict):
            raise ValueError("skill.invalid_site_policy")
    policy_digest = contract.canonical_digest(overlay) if overlay is not None else None
    for _ in range(3):
        target, signature = _snapshot_key(directory)
        key = target, signature, policy_digest
        with _LOCK:
            if _CACHE["key"] == key:
                return _CACHE["index"], _CACHE["errors"]
        skills, errors = contract.load_skills_from_dir(target, include_conflicts=True)
        if overlay is not None:
            skills, _ = contract.apply_site_policy_overlay(skills, overlay)
        index = SkillIndex(skills)
        if _snapshot_key(directory) == (target, signature):
            with _LOCK:
                _CACHE.update(key=key, index=index, errors=errors)
            return index, errors
    raise ValueError("skill.snapshot_unstable")


def load_skills(*, directory=None, site_policy=None, _for_routing=False):
    target = Path(directory) if directory is not None else skill_dir()
    if target is None:
        return [], []
    try:
        index, errors = _snapshot(target.absolute(), site_policy)
    except (OSError, UnicodeError, ValueError) as exc:
        raise failure(Refused, "技能目录或站点覆盖策略无效，请核查发布版本",
                      "skill.snapshot_unavailable", "skill_workflows") from exc
    # Avoid exposing mutable manifest dictionaries from a long-lived snapshot.
    return (index if _for_routing else copy.deepcopy(list(index))), copy.deepcopy(errors)


def routing_index(caps=None):
    skills, _ = load_skills(_for_routing=True)
    if isinstance(caps, managed_series.Catalog) and caps.skills:
        return SkillIndex([*skills, *caps.skills])
    return skills if isinstance(skills, SkillIndex) else SkillIndex(skills)


def select_feedback_step(task, goals, tools, values_by_tool, history, *, unmet=None, skills=None, trace=None):
    if not enabled() and skills is None:
        return None
    loaded = skills if skills is not None else routing_index().feedback
    decision = contract.select_feedback_step(
        task, goals, tools, values_by_tool, history, loaded, unmet=unmet
    )
    if decision and trace:
        trace("planner.skill_selected", {
            "layer": "planner",
            "module": "skill_workflows",
            "provider": decision["provider"],
            "skill_id": decision["skill"]["id"],
            "skill_version": decision["skill"]["version"],
            "skill_digest": decision["skill"]["digest"],
            "rule": decision["skill"]["rule"],
            "tool": decision["tool"],
            "args": decision["args"],
        })
    return decision


def match_direct_request(text, caps, *, skills=None, trace=None):
    if not enabled() and skills is None:
        return None
    loaded = skills if skills is not None else routing_index(caps)
    matched = contract.match_direct_skill(text, caps, loaded.direct if isinstance(loaded, SkillIndex) else loaded)
    if matched and isinstance(loaded, SkillIndex) and loaded.lookup(matched["skill"]["id"]) is None:
        raise _refusal("skill.duplicate_id")
    return trace_direct_match(matched, trace)


def station_direct_matches(text):
    """Find complete declared requests before consulting station admission."""
    if not enabled():
        return []
    matches = []
    compound = re.search(r"然后|之后|接着|顺便|同时|并且|再去|再到|再帮我|随后|\b(?:then|also)\b", text, re.I)
    index = routing_index()
    try:
        for skill, args in index.family_matches(text):
            matched = skill_family.resolve_matches([(skill, args)], None, text=text)
            matches.append((copy.deepcopy(skill), matched))
    except ValueError as exc:
        raise _refusal(exc) from exc
    if not compound:
        for skill in index.direct:
            matched = contract.match_direct_skill(text, None, [skill], fullmatch_only=True)
            if matched:
                matches.append((copy.deepcopy(skill), matched))
    return matches


def match_repeat_request(text, caps, skills, trace=None):
    if isinstance(skills, SkillIndex):
        skills = skills.repeats
    return trace_direct_match(contract.match_repeat_skill(text, caps, skills), trace)


def _refusal(exc):
    return failure(Refused, "已登记技能存在歧义、参数或依赖变化，需复核该技能",
                   str(exc), "skill_workflows")


def match_family_request(text, caps, skills, trace=None):
    try:
        if isinstance(skills, SkillIndex):
            return trace_direct_match(skills.match_family(text, caps), trace)
        return trace_direct_match(skill_family.match_family_skill(text, caps, skills), trace)
    except ValueError as exc:
        raise _refusal(exc) from exc


def resolve_invocation(invocation, caps=None, trace=None):
    """Resolve a bound entity alias or a managed array, without granting tool authority.

    Pass the returned text and direct_match through planning.plan before use.
    The canonical text undergoes the same intent and effect checks as ordinary
    requests. An explicit ID cannot override ambiguity or version drift.
    """
    required = {"skill_id", "params"}
    if (not enabled() or not isinstance(invocation, dict)
            or not required <= set(invocation) <= required | {"digest"}
            or not isinstance(invocation["skill_id"], str)
            or not isinstance(invocation["params"], dict)):
        raise _refusal("skill.invalid_invocation")
    if caps is None and managed_series.reader is not None:
        from agent.kernel.catalog import task_registry
        try:
            caps = task_registry()
        except Unavailable as exc:
            raise _refusal("skill.invocation_unavailable") from exc
    index = routing_index(caps)
    skill = index.lookup(invocation["skill_id"])
    if skill and "managed_revision" in skill:
        try:
            text, proposal = managed_series.resolve(invocation, skill, caps, index)
        except ValueError as exc:
            raise _refusal(exc) from exc
        return text, trace_direct_match(proposal, trace)
    if not skill or "entity_catalog" not in skill.get("request_family", {}):
        raise _refusal("skill.invocation_unavailable")
    if "digest" in invocation and invocation["digest"] != skill["digest"]:
        raise _refusal("skill.invocation_changed")
    family, aliases = skill["request_family"], invocation["params"]
    if (set(aliases) != set(family["slots"]) or any(not isinstance(value, str)
            or value not in family["slots"][name] for name, value in aliases.items())):
        raise _refusal("skill.invalid_parameters")
    text = family["templates"][0].format_map(aliases)
    proposal = match_family_request(text, caps, index)
    if (not proposal or proposal["skill"]["digest"] != skill["digest"]
            or contract.match_direct_skill(text, None, index.direct)):
        raise _refusal("skill.invocation_ambiguous")
    return text, trace_direct_match(proposal, trace)


def revalidate_direct(text, caps, proposal, trace=None):
    """Re-read the selected snapshot after station admission or task restore."""
    if not enabled() or not isinstance(proposal, dict):
        raise _refusal("skill.invocation_unavailable")
    index = routing_index(caps)
    families = match_family_request(text, caps, index)
    direct = [match for skill in index.direct
              if (match := contract.match_direct_skill(text, None, [skill], fullmatch_only=True))]
    if families:
        if direct or contract.match_direct_skill(text, None, index.direct):
            raise _refusal("skill.invocation_ambiguous")
        fresh = families
    elif len(direct) == 1:
        current = index.lookup(direct[0]["skill"]["id"])
        fresh = contract.match_direct_skill(text, caps, [current], fullmatch_only=True) if current else None
    else:
        fresh = None
    if fresh is None or contract.canonical_digest(fresh) != contract.canonical_digest(proposal):
        raise _refusal("skill.invocation_changed")
    return trace_direct_match(fresh, trace)


def trace_direct_match(matched, trace):
    if matched and trace:
        trace("planner.skill_selected", {
            "layer": "planner",
            "module": "skill_workflows",
            "provider": matched["provider"],
            "skill_id": matched["skill"]["id"],
            "skill_version": matched["skill"]["version"],
            "skill_digest": matched["skill"]["digest"],
            "rule": matched["skill"]["rule"],
            "steps": matched["steps"],
        })
    return matched


def _triggers(skill):
    """Agent Skill entry points. TaskProgram admission and station grants are separate."""
    triggers = []
    if skill["workflow_kind"] == "direct_workflow":
        triggers.append("direct_text")
    if skill["workflow_kind"] == "feedback_workflow":
        triggers.append("feedback")
    if "repeat_request" in skill:
        triggers.append("repeat_text")
    if "request_family" in skill:
        triggers.append("family_text")
    if "managed_revision" in skill or "entity_catalog" in skill.get("request_family", {}):
        triggers.append("skill_id")
    return triggers


def catalog_view(caps, *, directory=None):
    skills, errors = load_skills(directory=directory, _for_routing=True)
    managed = directory is None and isinstance(caps, managed_series.Catalog)
    if managed and caps.skills:
        skills = SkillIndex([*skills, *caps.skills])
    view = contract.summarize_catalog(skills, caps, errors=errors, enabled=enabled())
    if managed:
        view["managed_release"] = caps.release
    tool_status = caps if isinstance(caps, dict) else {}
    catalog = None
    for skill, row in zip(skills, view["skills"]):
        # Preserve historical ready, including catalog errors, even while routing is disabled.
        unavailable = []
        for name in skill["atomic_tools"]:
            cap = tool_status.get(name)
            if isinstance(cap, dict) and (cap.get("draining") or cap.get("status") in ("draining", "offline", "unavailable")):
                unavailable.append(name)
        row.update(dependencies_ready=row["ready"] and not unavailable, unavailable_tools=unavailable,
                   enabled=view["enabled"], triggers=_triggers(skill))
        if isinstance(skills, SkillIndex) and skills.lookup(skill["id"]) is None:
            row.update(ready=False, catalog_error="skill.duplicate_id")
        elif "entity_catalog" in skill.get("request_family", {}):
            try:
                if catalog is None:
                    catalog = skill_family.load_catalog()
                skill_family.validate_catalog_scope(skill, catalog=catalog)
            except ValueError as exc:
                row.update(ready=False, catalog_error=str(exc))
        active = row["ready"] and row["dependencies_ready"] and row["enabled"]
        row["available_triggers"] = list(row["triggers"]) if active else []
    return view
