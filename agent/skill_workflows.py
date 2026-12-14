"""SDD-074: Hot-reloadable runtime Skill Workflow registry and dispatcher for Agent."""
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

DEFAULT_SKILL_DIR = Path(__file__).resolve().parents[1] / "plugins" / "skills"

_LOCK = Lock()
_CACHE = {"dir": None, "sig": None, "skills": [], "errors": []}


def enabled():
    return os.getenv("EDGE_SKILL_WORKFLOWS", "1").strip().lower() not in ("0", "false", "off", "no")


def skill_dir():
    configured = os.getenv("EDGE_SKILL_DIR")
    if configured is not None:
        return Path(configured) if configured.strip() else None
    return DEFAULT_SKILL_DIR


def _dir_signature(directory):
    if directory is None or not directory.is_dir():
        return None
    entries = []
    for path in sorted(directory.glob("*.skill.json")):
        try:
            st = path.stat()
            entries.append((path.name, st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    return tuple(entries)


def site_policy_path():
    configured = os.getenv("EDGE_SITE_POLICY_PATH")
    return Path(configured) if configured and configured.strip() else None


def load_skills(*, directory=None, site_policy=None):
    target = Path(directory) if directory is not None else skill_dir()
    overlay = site_policy
    policy_file = site_policy_path() if overlay is None else None
    if policy_file is not None:
        # A configured policy is mandatory, even if the core manifest cache is warm.
        try:
            overlay = json.loads(policy_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise contract.SitePolicyViolation(f"cannot load site policy: {policy_file}") from exc
        if not isinstance(overlay, dict):
            raise contract.SitePolicyViolation(f"{policy_file}: expected a site policy object")
    if overlay is not None and (target is None or not target.is_dir()):
        raise contract.SitePolicyViolation("site policy requires a core skill directory")
    if target is None:
        return [], []
    sig = _dir_signature(target)
    with _LOCK:
        if _CACHE["dir"] == target and _CACHE["sig"] == sig:
            skills, errors = list(_CACHE["skills"]), list(_CACHE["errors"])
        else:
            skills = None
            errors = None
    if skills is None:
        skills, errors = contract.load_skills_from_dir(target)
        with _LOCK:
            _CACHE.update(dir=target, sig=sig, skills=skills, errors=errors)
        skills, errors = list(skills), list(errors)
    if overlay is not None:
        if errors:
            raise contract.SitePolicyViolation("site policy requires a fully validated core skill library")
        skills, _ = contract.apply_site_policy_overlay(skills, overlay)
    return skills, errors


def select_feedback_step(task, goals, tools, values_by_tool, history, *, unmet=None, skills=None, trace=None):
    if not enabled() and skills is None:
        return None
    loaded = skills if skills is not None else load_skills()[0]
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
    loaded = skills if skills is not None else load_skills()[0]
    matched = contract.match_direct_skill(text, caps, loaded)
    return trace_direct_match(matched, trace)


def station_direct_matches(text):
    """Find complete declared requests before consulting station admission."""
    if not enabled() or re.search(r"然后|之后|接着|顺便|同时|并且|再去|再到|再帮我|随后|\b(?:then|also)\b", text, re.I):
        return []
    matches = []
    for skill in load_skills()[0]:
        matched = contract.match_direct_skill(text, None, [skill], fullmatch_only=True)
        if matched:
            matches.append((skill, matched))
    return matches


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


def catalog_view(caps, *, directory=None):
    skills, errors = load_skills(directory=directory)
    return contract.summarize_catalog(skills, caps, errors=errors, enabled=enabled())
