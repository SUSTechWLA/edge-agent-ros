"""Model Context Protocol (MCP) Server for Direct Codex CLI / Claude Code Robot Control (SDD-070).

Exposes our robot's multimodal sensors, ROS 2 graph inspector, shielded actuation
primitives, and AST-verified Python skill sandbox over standard JSON-RPC 2.0 MCP
(`initialize`, `tools/list`, `tools/call`), enabling external coding/embodied
agents (`codex`, `claude`, custom Astra clients) to operate the robot directly
while keeping 100% of commands inside the bottom-layer 20 Hz SafetyShield.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable

from .sandbox import SandboxedSkillRunner


MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "inspect_ros_graph",
        "description": "Inspect live ROS 2 nodes, topics, QoS durability, services, and TF tree readiness.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "capture_multimodal_scene",
        "description": "Read fresh robot pose, directional LiDAR clearances (front/rear/left/right), and RGB-D detections.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "move_body_delta",
        "description": "Execute a closed-loop body-frame micro-step (dx_m, dy_m, dyaw_deg) guarded by the 20 Hz SafetyShield.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dx_m": {"type": "number", "minimum": -0.60, "maximum": 0.60},
                "dy_m": {"type": "number", "minimum": -0.60, "maximum": 0.60},
                "dyaw_deg": {"type": "number", "minimum": -60.0, "maximum": 60.0},
                "max_speed_mps": {"type": "number", "minimum": 0.05, "maximum": 0.45},
                "reason": {"type": "string"},
            },
            "required": ["dx_m", "dyaw_deg"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pulse_twist",
        "description": "Send a bounded velocity pulse (100-1500 ms) that automatically settles to SafeHold when finished.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "linear_x_mps": {"type": "number", "minimum": -0.40, "maximum": 0.50},
                "linear_y_mps": {"type": "number", "minimum": -0.35, "maximum": 0.35},
                "angular_z_radps": {"type": "number", "minimum": -1.00, "maximum": 1.00},
                "duration_ms": {"type": "integer", "minimum": 100, "maximum": 1500},
                "reason": {"type": "string"},
            },
            "required": ["linear_x_mps", "angular_z_radps", "duration_ms"],
            "additionalProperties": False,
        },
    },
    {
        "name": "synthesize_and_run_skill",
        "description": "Run a custom Python control/perception script `def run_skill(obs, robot): ...` inside the AST-verified hardware safety sandbox.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_name": {"type": "string"},
                "skill_code": {"type": "string"},
            },
            "required": ["skill_name", "skill_code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "emergency_safe_hold",
        "description": "Immediately engage zero-velocity / StandLock SafeHold.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


class EdgeRobotMCPServer:
    """JSON-RPC 2.0 MCP handler bridging Codex / Claude Code to our shielded robot APIs."""

    def __init__(
        self,
        *,
        sense_fn: Callable[[], dict[str, Any]],
        dispatch_primitive: Callable[[dict[str, Any]], dict[str, Any]],
        safe_hold_fn: Callable[[], None],
        inspect_graph_fn: Callable[[], dict[str, Any]] | None = None,
        skill_runner: SandboxedSkillRunner | None = None,
    ) -> None:
        self._sense_fn = sense_fn
        self._dispatch_primitive = dispatch_primitive
        self._safe_hold_fn = safe_hold_fn
        self._inspect_graph_fn = inspect_graph_fn or (lambda: {"ready": True})
        self._skill_runner = skill_runner or SandboxedSkillRunner()

    def handle_jsonrpc(self, request: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

        method = request.get("method")
        req_id = request.get("id")
        params = request.get("params") or {}

        # Notifications have no id and expect no response
        if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "edge-agent-ros-frontier-harness", "version": "1.1.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                payload = self._call_tool(name, args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                        "isError": False,
                    },
                }
            except Exception as exc:  # noqa: BLE001
                self._safe_hold_fn()
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                        "isError": True,
                    },
                }

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "inspect_ros_graph":
            return self._inspect_graph_fn()
        if name == "capture_multimodal_scene":
            return self._sense_fn()
        if name == "emergency_safe_hold":
            self._safe_hold_fn()
            return {"outcome": "SAFE_HOLD_ENGAGED"}
        if name == "move_body_delta":
            return self._dispatch_primitive(
                {
                    "primitive": "BODY_DELTA_POSE",
                    "reason": str(args.get("reason") or "mcp_move_delta")[:200],
                    "dx_m": float(args.get("dx_m", 0.0)),
                    "dy_m": float(args.get("dy_m", 0.0)),
                    "dyaw_deg": float(args.get("dyaw_deg", 0.0)),
                    "max_speed_mps": float(args.get("max_speed_mps", 0.20)),
                }
            )
        if name == "pulse_twist":
            return self._dispatch_primitive(
                {
                    "primitive": "BOUNDED_TWIST_PULSE",
                    "reason": str(args.get("reason") or "mcp_pulse_twist")[:200],
                    "linear_x_mps": float(args.get("linear_x_mps", 0.0)),
                    "linear_y_mps": float(args.get("linear_y_mps", 0.0)),
                    "angular_z_radps": float(args.get("angular_z_radps", 0.0)),
                    "duration_ms": int(args.get("duration_ms", 400)),
                }
            )
        if name == "synthesize_and_run_skill":
            report = self._skill_runner.run(
                skill_name=str(args.get("skill_name") or "mcp_skill"),
                code=str(args.get("skill_code") or ""),
                initial_obs=self._sense_fn(),
                sense_fn=self._sense_fn,
                dispatch_primitive=self._dispatch_primitive,
                safe_hold_fn=self._safe_hold_fn,
                inspect_graph_fn=self._inspect_graph_fn,
            )
            return report.to_dict()
        raise ValueError(f"unknown_mcp_tool:{name}")

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            resp = self.handle_jsonrpc(json.loads(raw))
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
