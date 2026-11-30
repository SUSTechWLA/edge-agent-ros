"""AST-Verified & Step-Bounded Python Hardware Control Script Sandbox (SDD-070).

Allows high-IQ frontier models (GPT-6 Astra / Codex, Claude Code, Gemini Robotics)
to write custom Python perception probes and closed-loop hardware control scripts
on the fly (`def run_skill(obs, robot): ...`), while enforcing strict bottom-layer
guardrails:
  1. Static AST verification: forbids `import`, `__dunder__` escapes, file/network/OS
     syscalls, `eval`/`exec`/`open`/`getattr`, and class definitions.
  2. Loop & motion step budgets: injects deterministic loop iteration counters so an
     LLM-authored `while` or `for` loop can NEVER hang the controller, and caps total
     hardware actuation calls per script (`max_motion_calls`).
  3. Bottom-layer hardware shield delegation: `robot.drive_pulse(...)`,
     `robot.move_delta(...)`, and `robot.set_dof(...)` never touch raw `/cmd_vel`;
     every single call passes through the underlying 20 Hz `SafetyShield`, returning
     the real `DirectControlReceipt` (including `SHIELD_VETO_OBSTACLE` or
     `SHIELD_VETO_UNREASONABLE_COMMAND`) back to the script!
  4. Automatic post-script `SafeHold`: whether the script returns normally, hits a
     veto, or raises an exception, `robot.emergency_hold()` is guaranteed in `finally`.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
import hashlib
import math
from typing import Any, Callable


FORBIDDEN_AST_NODES = (
    ast.Import,
    ast.ImportFrom,
    ast.ClassDef,
    ast.AsyncFunctionDef,
    ast.Await,
    ast.Yield,
    ast.YieldFrom,
    ast.Global,
    ast.Nonlocal,
    ast.Try,
    ast.TryStar if hasattr(ast, "TryStar") else ast.Try,
    ast.With,
    ast.AsyncWith,
    ast.Delete,
)

FORBIDDEN_CALL_NAMES = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "input",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "type",
        "__import__",
        "breakpoint",
        "memoryview",
    }
)


class SkillSecurityError(ValueError):
    """Raised when an LLM-authored script violates sandbox AST or runtime budgets."""


class SkillBudgetExceeded(RuntimeError):
    """Raised when an LLM-authored script exceeds loop or actuation call budgets."""


def verify_skill_ast(code: str, *, max_code_chars: int = 8192, max_ast_nodes: int = 800) -> ast.Module:
    """Statically verify that LLM-authored Python skill code contains no sandbox escapes."""
    if not isinstance(code, str) or not code.strip():
        raise SkillSecurityError("empty_skill_code")
    if len(code) > max_code_chars:
        raise SkillSecurityError("skill_code_too_large")

    try:
        tree = ast.parse(code, filename="<frontier_skill>", mode="exec")
    except SyntaxError as exc:
        raise SkillSecurityError(f"skill_syntax_error:{exc.msg}:line_{exc.lineno}") from exc

    nodes = list(ast.walk(tree))
    if len(nodes) > max_ast_nodes:
        raise SkillSecurityError("skill_ast_too_complex")

    has_entry = False
    for node in nodes:
        if isinstance(node, FORBIDDEN_AST_NODES):
            raise SkillSecurityError(f"forbidden_syntax:{type(node).__name__}")
        if isinstance(node, ast.FunctionDef) and node.name == "run_skill":
            has_entry = True
        if isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in FORBIDDEN_CALL_NAMES:
                raise SkillSecurityError(f"forbidden_identifier:{node.id}")
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                raise SkillSecurityError(f"forbidden_private_attribute:{node.attr}")

    if not has_entry:
        raise SkillSecurityError("missing_run_skill_entrypoint")
    return tree


class _LoopMeterTransformer(ast.NodeTransformer):
    """Inject `_tick_loop()` at the top of every `for` and `while` body to prevent infinite loops."""

    def visit_While(self, node: ast.While) -> ast.AST:
        self.generic_visit(node)
        guard = ast.Expr(value=ast.Call(func=ast.Name(id="_tick_loop", ctx=ast.Load()), args=[], keywords=[]))
        node.body.insert(0, guard)
        return node

    def visit_For(self, node: ast.For) -> ast.AST:
        self.generic_visit(node)
        guard = ast.Expr(value=ast.Call(func=ast.Name(id="_tick_loop", ctx=ast.Load()), args=[], keywords=[]))
        node.body.insert(0, guard)
        return node


def _safe_range(*args: int) -> range:
    r = range(*args)
    if len(r) > 256:
        raise SkillBudgetExceeded("range_length_exceeds_256")
    return r


SAFE_MATH_NAMESPACE = {
    "pi": math.pi,
    "tau": math.tau,
    "sqrt": math.sqrt,
    "hypot": math.hypot,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "atan2": math.atan2,
    "asin": math.asin,
    "acos": math.acos,
    "radians": math.radians,
    "degrees": math.degrees,
    "isfinite": math.isfinite,
    "fabs": math.fabs,
    "floor": math.floor,
    "ceil": math.ceil,
}


class SafeMathProxy:
    """Read-only math helper exposed to synthesized robot skills."""

    def __init__(self) -> None:
        for k, v in SAFE_MATH_NAMESPACE.items():
            setattr(self, k, v)


@dataclass
class SkillExecutionReport:
    skill_name: str
    code_sha256: str
    succeeded: bool
    status: str
    return_value: Any
    motion_calls: int
    veto_count: int
    logs: list[str] = field(default_factory=list)
    receipts: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_name": self.skill_name,
            "code_sha256": self.code_sha256,
            "succeeded": self.succeeded,
            "status": self.status,
            "return_value": self.return_value,
            "motion_calls": self.motion_calls,
            "veto_count": self.veto_count,
            "logs": list(self.logs),
            "receipts": list(self.receipts),
            "error": self.error,
        }


class SafeRobotScriptProxy:
    """Hardware control proxy passed as `robot` into `run_skill(obs, robot)`.

    Every motion method delegates directly to the underlying 20 Hz SafetyShield
    executor (`dispatch_primitive`), never bypassing kinematic or obstacle limits.
    """

    def __init__(
        self,
        *,
        sense_fn: Callable[[], dict[str, Any]],
        dispatch_primitive: Callable[[dict[str, Any]], dict[str, Any]],
        safe_hold_fn: Callable[[], None],
        inspect_graph_fn: Callable[[], dict[str, Any]] | None = None,
        max_motion_calls: int = 12,
    ) -> None:
        self._sense_fn = sense_fn
        self._dispatch_primitive = dispatch_primitive
        self._safe_hold_fn = safe_hold_fn
        self._inspect_graph_fn = inspect_graph_fn or (lambda: {"ready": True})
        self._max_motion_calls = max_motion_calls
        self.motion_calls = 0
        self.veto_count = 0
        self.logs: list[str] = []
        self.receipts: list[dict[str, Any]] = []

    def _record_dispatch(self, raw_cmd: dict[str, Any]) -> dict[str, Any]:
        if self.motion_calls >= self._max_motion_calls:
            self._safe_hold_fn()
            raise SkillBudgetExceeded(f"exceeded_max_motion_calls:{self._max_motion_calls}")
        self.motion_calls += 1
        receipt = self._dispatch_primitive(raw_cmd)
        self.receipts.append(receipt)
        if str(receipt.get("outcome", "")).startswith("SHIELD_VETO") or receipt.get("outcome") == "UNSUPPORTED_MORPHOLOGY_DOF":
            self.veto_count += 1
        return receipt

    def sense(self) -> dict[str, Any]:
        """Read fresh multimodal telemetry, sector clearances, and visual detections."""
        return self._sense_fn()

    def inspect_ros_graph(self) -> dict[str, Any]:
        """Inspect live ROS 2 nodes, topics, QoS, and TF readiness."""
        return self._inspect_graph_fn()

    def log(self, message: str) -> None:
        if len(self.logs) < 32:
            self.logs.append(str(message)[:240])

    def drive_pulse(
        self,
        vx: float = 0.0,
        wz: float = 0.0,
        duration_ms: int = 400,
        vy: float = 0.0,
        reason: str = "script_pulse",
    ) -> dict[str, Any]:
        """Issue a bounded velocity pulse protected by the bottom-layer 20 Hz SafetyShield."""
        return self._record_dispatch(
            {
                "primitive": "BOUNDED_TWIST_PULSE",
                "reason": str(reason)[:200] or "script_pulse",
                "linear_x_mps": vx,
                "linear_y_mps": vy,
                "angular_z_radps": wz,
                "duration_ms": int(duration_ms),
            }
        )

    def move_delta(
        self,
        dx_m: float = 0.0,
        dy_m: float = 0.0,
        dyaw_deg: float = 0.0,
        max_speed_mps: float = 0.20,
        reason: str = "script_delta",
    ) -> dict[str, Any]:
        """Execute a closed-loop body-frame micro-step protected by the 20 Hz SafetyShield."""
        return self._record_dispatch(
            {
                "primitive": "BODY_DELTA_POSE",
                "reason": str(reason)[:200] or "script_delta",
                "dx_m": dx_m,
                "dy_m": dy_m,
                "dyaw_deg": dyaw_deg,
                "max_speed_mps": max_speed_mps,
            }
        )

    def set_dof(self, dof_name: str, target_value: float, reason: str = "script_dof") -> dict[str, Any]:
        """Command an embodiment-specific DOF (e.g. quadruped body_height or arm gripper_width)."""
        return self._record_dispatch(
            {
                "primitive": "MORPHOLOGY_ACTION",
                "reason": str(reason)[:200] or "script_dof",
                "morphology_dof": str(dof_name),
                "morphology_target": target_value,
            }
        )

    def stop(self) -> dict[str, Any]:
        """Immediately engage SafeHold zero-velocity latch."""
        self._safe_hold_fn()
        return {"outcome": "SAFE_HOLD_ENGAGED"}


class SandboxedSkillRunner:
    """Compiles, instruments, and runs frontier-model-authored Python hardware skills safely."""

    def __init__(self, *, max_loop_iters: int = 400, max_motion_calls: int = 12) -> None:
        self.max_loop_iters = max_loop_iters
        self.max_motion_calls = max_motion_calls

    def run(
        self,
        *,
        skill_name: str,
        code: str,
        initial_obs: dict[str, Any],
        sense_fn: Callable[[], dict[str, Any]],
        dispatch_primitive: Callable[[dict[str, Any]], dict[str, Any]],
        safe_hold_fn: Callable[[], None],
        inspect_graph_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> SkillExecutionReport:
        code_sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
        try:
            tree = verify_skill_ast(code)
        except SkillSecurityError as exc:
            safe_hold_fn()
            return SkillExecutionReport(
                skill_name=skill_name,
                code_sha256=code_sha,
                succeeded=False,
                status="AST_REJECTED",
                return_value=None,
                motion_calls=0,
                veto_count=0,
                error=str(exc),
            )

        instrumented = _LoopMeterTransformer().visit(tree)
        ast.fix_missing_locations(instrumented)

        loop_counter = [0]

        def _tick_loop() -> None:
            loop_counter[0] += 1
            if loop_counter[0] > self.max_loop_iters:
                raise SkillBudgetExceeded(f"exceeded_max_loop_iters:{self.max_loop_iters}")

        safe_builtins = {
            "abs": abs,
            "min": min,
            "max": max,
            "sum": sum,
            "len": len,
            "round": round,
            "sorted": sorted,
            "enumerate": enumerate,
            "zip": zip,
            "all": all,
            "any": any,
            "bool": bool,
            "int": int,
            "float": float,
            "str": str,
            "list": list,
            "dict": dict,
            "tuple": tuple,
            "range": _safe_range,
            "True": True,
            "False": False,
            "None": None,
        }

        proxy = SafeRobotScriptProxy(
            sense_fn=sense_fn,
            dispatch_primitive=dispatch_primitive,
            safe_hold_fn=safe_hold_fn,
            inspect_graph_fn=inspect_graph_fn,
            max_motion_calls=self.max_motion_calls,
        )
        env: dict[str, Any] = {
            "__builtins__": safe_builtins,
            "math": SafeMathProxy(),
            "_tick_loop": _tick_loop,
        }

        try:
            compiled = compile(instrumented, "<frontier_skill>", "exec")
            exec(compiled, env, env)  # noqa: S102 - AST-verified & builtin-restricted sandbox
            fn = env.get("run_skill")
            if not callable(fn):
                raise SkillSecurityError("run_skill_not_callable")
            ret = fn(initial_obs, proxy)
            return SkillExecutionReport(
                skill_name=skill_name,
                code_sha256=code_sha,
                succeeded=True,
                status="SKILL_COMPLETED",
                return_value=ret,
                motion_calls=proxy.motion_calls,
                veto_count=proxy.veto_count,
                logs=proxy.logs,
                receipts=proxy.receipts,
            )
        except SkillBudgetExceeded as exc:
            return SkillExecutionReport(
                skill_name=skill_name,
                code_sha256=code_sha,
                succeeded=False,
                status="BUDGET_EXCEEDED_SAFE_HELD",
                return_value=None,
                motion_calls=proxy.motion_calls,
                veto_count=proxy.veto_count,
                logs=proxy.logs,
                receipts=proxy.receipts,
                error=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - Any error in model script triggers immediate SafeHold
            return SkillExecutionReport(
                skill_name=skill_name,
                code_sha256=code_sha,
                succeeded=False,
                status="RUNTIME_ERROR_SAFE_HELD",
                return_value=None,
                motion_calls=proxy.motion_calls,
                veto_count=proxy.veto_count,
                logs=proxy.logs,
                receipts=proxy.receipts,
                error=f"{type(exc).__name__}:{exc}",
            )
        finally:
            # Unconditional bottom-layer safety guarantee: always return robot to SafeHold on exit
            safe_hold_fn()
