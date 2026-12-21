"""SDD-105 admission based on trusted site declarations, never on a tool name."""
from __future__ import annotations

import re


_MOTION = re.compile(
    r"(?:^|[^a-z0-9])(?:arrival|arrived|observed_xy|motion|movement|navigation|navigate|"
    r"actuation|physical|grasp|manipulation|locomotion|cmd_vel)(?:$|[^a-z0-9])", re.I
)


def nonphysical_tool(cap: dict) -> bool:
    """Idempotency alone makes no promise about physical effects."""
    if not isinstance(cap, dict) or cap.get("effect") not in ("read", "idempotent"):
        return False
    if (cap.get("physical_effect", "none" if cap["effect"] == "read" else None) != "none"
            or cap.get("accepts_entity_binding", False) is not False
            or cap.get("class") == "physical" or cap.get("physical", False) is not False
            or any(key in cap for key in ("_physical", "entity_binding", "device_lease", "stop_protocol"))):
        return False
    outcomes = cap.get("outcomes", {})
    terms = cap.get("outcome_terms", {})
    return (isinstance(outcomes, dict) and isinstance(terms, dict)
            and all(isinstance(name, str) and not _MOTION.search(name)
                    for name in (*outcomes, *outcomes.values(), *terms)))
