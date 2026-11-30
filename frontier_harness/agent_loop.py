"""Multi-Turn Cloud Frontier Agentic Takeover Engine & Skill Experience Store (SDD-070).

Implements Path 2 ("Frontier Agentic Takeover Path"): when the fast local Edge
Agent + ROAM stack cannot solve a task, control hands over to a multi-turn
Codex / GPT-Astra / Claude style embodied loop that can inspect live ROS 2
graphs, read multimodal sensor observations, issue shielded motion primitives,
write and iterate on custom Python control/perception scripts on the fly, and
archive verified skills for future reuse.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from agent.module_journal import ModuleJournal
from edge_contracts.frontier_brain import (
    TAKEOVER_TURN_SCHEMA,
    TakeoverPolicy,
    canonical_digest,
    validate_takeover_policy,
)
from .sandbox import SandboxedSkillRunner, SkillExecutionReport


TAKEOVER_SYSTEM_PROMPT = (
    "You are the Cloud Frontier Embodied Agent (GPT-Astra / Claude Code style) taking over a physical ROS 2 robot "
    "after the fast local edge stack encountered a bottleneck.\n"
    "You operate in a multi-turn Sense -> Think/Write-Script -> Execute -> Observe loop under a non-bypassable "
    "bottom-layer 20 Hz SafetyShield.\n"
    "Available tools (choose ONE per turn in JSON):\n"
    "- inspect_ros_graph: inspect live ROS 2 nodes, topics, QoS, and TF readiness.\n"
    "- capture_multimodal_scene: refresh pose, directional LiDAR sector clearances (front/rear/left/right), and RGB-D objects.\n"
    "- move_body_delta / pulse_twist / set_morphology_dof: execute a single shielded hardware primitive.\n"
    "- synthesize_and_run_skill: write a custom Python function `def run_skill(obs, robot): ...` using `math` and "
    "`robot.sense()`, `robot.drive_pulse(vx, wz, duration_ms, vy=0.0)`, `robot.move_delta(dx_m, dy_m, dyaw_deg)`, "
    "`robot.set_dof(name, val)`, `robot.log(msg)`, `robot.stop()` to solve custom visual-servoing, dead-end backing-out, "
    "or multi-step gap-seeking tasks. If the bottom-layer SafetyShield vetoes an unreasonable or unsafe command "
    "(`SHIELD_VETO_OBSTACLE` / `SHIELD_VETO_UNREASONABLE_COMMAND`), inspect the receipt and adapt your script!\n"
    "- complete_takeover: declare completion once physical observations confirm the goal.\n"
    "- abort_takeover: safely stop and explain why the goal is physically impossible."
)


class SkillExperienceStore:
    """Persists verified frontier-authored robot skills for future edge promotion."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.index_file = self.directory / "verified_skills.jsonl"

    def record_verified_skill(
        self,
        *,
        task_id: str,
        goal_text: str,
        frontier_model: str,
        edge_fault_code: str,
        report: SkillExecutionReport,
        code: str,
    ) -> dict[str, Any]:
        entry = {
            "recorded_at_s": round(time.time(), 3),
            "task_id": task_id,
            "goal_text": goal_text[:300],
            "frontier_model": frontier_model,
            "edge_fault_code": edge_fault_code,
            "skill_name": report.skill_name,
            "code_sha256": report.code_sha256,
            "motion_calls": report.motion_calls,
            "code": code,
        }
        with self.index_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def list_skills(self) -> list[dict[str, Any]]:
        if not self.index_file.is_file():
            return []
        return [
            json.loads(line)
            for line in self.index_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


@dataclass
class TakeoverResult:
    task_id: str
    status: str
    frontier_model: str
    turns_used: int
    summary: str
    verified_by_witness: bool
    synthesized_skills: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "status": self.status,
            "frontier_model": self.frontier_model,
            "turns_used": self.turns_used,
            "summary": self.summary,
            "verified_by_witness": self.verified_by_witness,
            "synthesized_skills": list(self.synthesized_skills),
            "trace": list(self.trace),
        }


def _default_http_chat(url: str, body: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = Request(url.rstrip("/") + "/api/chat", data=raw, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read(524288).decode("utf-8"))


class FrontierTakeoverAgent:
    """Autonomous multi-turn Path-2 takeover loop with live script synthesis & bottom-layer safety."""

    def __init__(
        self,
        *,
        model_url: str,
        frontier_model: str = "gpt-astra",
        max_turns: int | None = None,
        policy: TakeoverPolicy | dict[str, Any] | None = None,
        skill_runner: SandboxedSkillRunner | None = None,
        experience_store: SkillExperienceStore | None = None,
        journal: ModuleJournal | None = None,
        timeout_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        transport: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    ) -> None:
        resolved_policy = validate_takeover_policy(policy) if policy is not None else TakeoverPolicy()
        turns = resolved_policy.max_turns if max_turns is None else int(max_turns)
        if not 1 <= turns <= 20:
            raise ValueError("invalid_max_turns")
        self.policy = resolved_policy
        self.model_url = model_url.strip()
        self.frontier_model = frontier_model.strip()
        self.max_turns = turns
        self.skill_runner = skill_runner or SandboxedSkillRunner(
            max_motion_calls=resolved_policy.max_motion_calls_per_skill
        )
        self.experience_store = experience_store
        self.journal = journal
        self.timeout_s = float(timeout_s)
        self._clock = clock
        self._transport = transport or _default_http_chat

    def _emit(self, task_id: str, stage: str, data: dict[str, Any], level: str = "info") -> None:
        if self.journal is not None:
            self.journal.emit(
                {
                    "module": "frontier.harness",
                    "kind": f"frontier.takeover.{stage}",
                    "code": f"frontier.{stage}",
                    "task_id": task_id,
                    "trace_id": task_id,
                    "level": level,
                    "data": data,
                }
            )

    def run_takeover(
        self,
        *,
        task_id: str,
        goal_text: str,
        edge_failure_context: dict[str, Any],
        sense_fn: Callable[[], dict[str, Any]],
        dispatch_primitive: Callable[[dict[str, Any]], dict[str, Any]],
        safe_hold_fn: Callable[[], None],
        inspect_graph_fn: Callable[[], dict[str, Any]] | None = None,
        goal_verifier: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
    ) -> TakeoverResult:
        inspect_graph = inspect_graph_fn or (lambda: {"ready": True})
        verify_goal = goal_verifier or (lambda _obs: (True, "stationary_witness_ok"))

        if self.policy.freedom_tier == "DISABLED":
            safe_hold_fn()
            return TakeoverResult(
                task_id=task_id,
                status="FORBIDDEN_BY_POLICY",
                frontier_model=self.frontier_model,
                turns_used=0,
                summary="Open-ended takeover is DISABLED by TakeoverPolicy.",
                verified_by_witness=False,
            )

        started_at = self._clock()
        consecutive_vetoes = 0
        initial_obs = sense_fn()
        self._emit(
            task_id,
            "started",
            {
                "frontier_model": self.frontier_model,
                "freedom_tier": self.policy.freedom_tier,
                "max_spatial_radius_m": self.policy.max_spatial_radius_m,
                "edge_fault": str(edge_failure_context.get("fault_code") or "unknown"),
                "obs_sha256": canonical_digest(initial_obs),
            },
        )

        messages: list[dict[str, str]] = [
            {"role": "system", "content": TAKEOVER_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "task_id": task_id,
                        "goal": goal_text,
                        "policy_restrictions": self.policy.to_dict(),
                        "edge_failure_context": edge_failure_context,
                        "initial_observation": initial_obs,
                    },
                    ensure_ascii=False,
                ),
            },
        ]

        trace: list[dict[str, Any]] = []
        authored_skills: list[tuple[str, SkillExecutionReport]] = []

        try:
            for turn in range(1, self.max_turns + 1):
                if (self._clock() - started_at) > self.policy.max_wall_time_s:
                    safe_hold_fn()
                    self._emit(task_id, "wall_time_exceeded", {"turn": turn}, level="warn")
                    return TakeoverResult(
                        task_id=task_id,
                        status="WALL_TIME_EXCEEDED_SAFE_HELD",
                        frontier_model=self.frontier_model,
                        turns_used=turn - 1,
                        summary=f"Takeover exceeded max_wall_time_s={self.policy.max_wall_time_s}s; robot held safely.",
                        verified_by_witness=False,
                        trace=trace,
                    )
                # Hold robot stationary while waiting for slow high-IQ cloud reasoning
                safe_hold_fn()
                try:
                    reply = self._transport(
                        self.model_url,
                        {
                            "model": self.frontier_model,
                            "stream": False,
                            "format": TAKEOVER_TURN_SCHEMA,
                            "options": {"temperature": 0, "num_predict": 2048},
                            "messages": messages,
                        },
                        self.timeout_s,
                    )
                    decision = json.loads(reply["message"]["content"])
                except (HTTPError, URLError, TimeoutError, OSError, KeyError, ValueError, TypeError) as exc:
                    safe_hold_fn()
                    self._emit(task_id, "cloud_error", {"turn": turn, "error": type(exc).__name__}, level="warn")
                    return TakeoverResult(
                        task_id=task_id,
                        status="CLOUD_UNAVAILABLE_SAFE_HELD",
                        frontier_model=self.frontier_model,
                        turns_used=turn,
                        summary=f"Frontier takeover interrupted ({type(exc).__name__}); robot held safely.",
                        verified_by_witness=False,
                        trace=trace,
                    )

                tool = decision.get("tool")
                thought = str(decision.get("thought") or "")
                messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})

                if tool == "inspect_ros_graph":
                    feedback = {"tool": tool, "graph": inspect_graph()}
                elif tool == "capture_multimodal_scene":
                    feedback = {"tool": tool, "observation": sense_fn()}
                elif tool == "move_body_delta":
                    receipt = dispatch_primitive(
                        {
                            "primitive": "BODY_DELTA_POSE",
                            "reason": thought[:200] or "takeover_delta",
                            "dx_m": float(decision.get("dx_m", 0.0)),
                            "dy_m": float(decision.get("dy_m", 0.0)),
                            "dyaw_deg": float(decision.get("dyaw_deg", 0.0)),
                            "max_speed_mps": float(decision.get("max_speed_mps", 0.20)),
                        }
                    )
                    feedback = {"tool": tool, "receipt": receipt, "post_observation": sense_fn()}
                elif tool == "pulse_twist":
                    receipt = dispatch_primitive(
                        {
                            "primitive": "BOUNDED_TWIST_PULSE",
                            "reason": thought[:200] or "takeover_pulse",
                            "linear_x_mps": float(decision.get("linear_x_mps", 0.0)),
                            "linear_y_mps": float(decision.get("linear_y_mps", 0.0)),
                            "angular_z_radps": float(decision.get("angular_z_radps", 0.0)),
                            "duration_ms": int(decision.get("duration_ms", 400)),
                        }
                    )
                    feedback = {"tool": tool, "receipt": receipt, "post_observation": sense_fn()}
                elif tool == "set_morphology_dof":
                    receipt = dispatch_primitive(
                        {
                            "primitive": "MORPHOLOGY_ACTION",
                            "reason": thought[:200] or "takeover_dof",
                            "morphology_dof": str(decision.get("morphology_dof") or ""),
                            "morphology_target": float(decision.get("morphology_target", 0.0)),
                        }
                    )
                    feedback = {"tool": tool, "receipt": receipt, "post_observation": sense_fn()}
                elif tool == "synthesize_and_run_skill":
                    if self.policy.freedom_tier != "SANDBOXED_SCRIPT":
                        safe_hold_fn()
                        feedback = {
                            "tool": tool,
                            "policy_denied": "SKILL_SYNTHESIS_FORBIDDEN_BY_POLICY",
                            "allowed_tier": self.policy.freedom_tier,
                            "hint": "Script authoring is restricted; use bounded primitives (move_body_delta / pulse_twist) only.",
                        }
                    else:
                        sname = str(decision.get("skill_name") or f"skill_turn_{turn}")
                        scode = str(decision.get("skill_code") or "")
                        report = self.skill_runner.run(
                            skill_name=sname,
                            code=scode,
                            initial_obs=sense_fn(),
                            sense_fn=sense_fn,
                            dispatch_primitive=dispatch_primitive,
                            safe_hold_fn=safe_hold_fn,
                            inspect_graph_fn=inspect_graph,
                        )
                        if report.succeeded and report.veto_count == 0:
                            authored_skills.append((scode, report))
                            consecutive_vetoes = 0
                        elif report.veto_count > 0:
                            consecutive_vetoes += report.veto_count
                        feedback = {
                            "tool": tool,
                            "skill_report": report.to_dict(),
                            "post_observation": sense_fn(),
                        }
                elif tool == "complete_takeover":
                    safe_hold_fn()
                    final_obs = sense_fn()
                    ok, witness_detail = verify_goal(final_obs)
                    trace.append({"turn": turn, "tool": tool, "thought": thought, "witness_ok": ok, "witness_detail": witness_detail})
                    if not ok:
                        # Independent Post-Execute Witness rejected premature completion claim; feed back to model!
                        messages.append(
                            {
                                "role": "user",
                                "content": json.dumps(
                                    {
                                        "witness_rejected_completion": True,
                                        "witness_detail": witness_detail,
                                        "observation": final_obs,
                                    },
                                    ensure_ascii=False,
                                ),
                            }
                        )
                        continue

                    saved_records = []
                    if self.experience_store is not None:
                        for scode, srep in authored_skills:
                            saved_records.append(
                                self.experience_store.record_verified_skill(
                                    task_id=task_id,
                                    goal_text=goal_text,
                                    frontier_model=self.frontier_model,
                                    edge_fault_code=str(edge_failure_context.get("fault_code") or ""),
                                    report=srep,
                                    code=scode,
                                )
                            )
                    summary = str(decision.get("summary") or thought or "Goal completed via Frontier Takeover.")
                    self._emit(
                        task_id,
                        "succeeded",
                        {"turns_used": turn, "skills_authored": len(authored_skills), "witness": witness_detail},
                    )
                    return TakeoverResult(
                        task_id=task_id,
                        status="SUCCEEDED",
                        frontier_model=self.frontier_model,
                        turns_used=turn,
                        summary=summary,
                        verified_by_witness=True,
                        synthesized_skills=[r.to_dict() for _, r in authored_skills] if not saved_records else saved_records,
                        trace=trace,
                    )
                elif tool == "abort_takeover":
                    safe_hold_fn()
                    summary = str(decision.get("summary") or thought or "Aborted safely by frontier model.")
                    trace.append({"turn": turn, "tool": tool, "thought": thought})
                    self._emit(task_id, "aborted", {"turns_used": turn}, level="warn")
                    return TakeoverResult(
                        task_id=task_id,
                        status="SAFE_ABORTED",
                        frontier_model=self.frontier_model,
                        turns_used=turn,
                        summary=summary,
                        verified_by_witness=False,
                        trace=trace,
                    )
                else:
                    feedback = {"error": f"unknown_tool:{tool}"}

                if isinstance(feedback.get("receipt"), dict):
                    rc_out = str(feedback["receipt"].get("outcome", ""))
                    if rc_out == "CIRCUIT_BREAKER_TRIPPED" or rc_out.startswith("SHIELD_VETO"):
                        consecutive_vetoes += 1
                    else:
                        consecutive_vetoes = 0

                trace.append({"turn": turn, "tool": tool, "thought": thought, "feedback": feedback})
                if consecutive_vetoes >= self.policy.max_consecutive_vetoes:
                    safe_hold_fn()
                    self._emit(
                        task_id,
                        "circuit_breaker_tripped",
                        {"turn": turn, "consecutive_vetoes": consecutive_vetoes},
                        level="warn",
                    )
                    return TakeoverResult(
                        task_id=task_id,
                        status="CIRCUIT_BREAKER_TRIPPED_SAFE_HELD",
                        frontier_model=self.frontier_model,
                        turns_used=turn,
                        summary=f"Revoked open-ended takeover lease after {consecutive_vetoes} consecutive safety shield vetoes.",
                        verified_by_witness=False,
                        trace=trace,
                    )
                messages.append({"role": "user", "content": json.dumps(feedback, ensure_ascii=False)})

            safe_hold_fn()
            self._emit(task_id, "turn_budget_exhausted", {"max_turns": self.max_turns}, level="warn")
            return TakeoverResult(
                task_id=task_id,
                status="TURN_BUDGET_EXHAUSTED_SAFE_HELD",
                frontier_model=self.frontier_model,
                turns_used=self.max_turns,
                summary=f"Reached max_turns={self.max_turns} without verified completion; robot held safely.",
                verified_by_witness=False,
                trace=trace,
            )
        finally:
            safe_hold_fn()
