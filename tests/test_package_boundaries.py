"""SDD-049. Check the repository's Python import edges without loading ROS or plugins."""
import ast
from importlib.util import resolve_name
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOTS = {"calibration", "collab_eval", "evidence", "exploration", "frontier_harness", "model_provider",
                "navigation", "ros_adapter", "scene", "sessions_plugin", "skill_consolidator", "task_recorder"}
GROUPS = {"examples", "perception", "plugins"}
LAYERS = {"agent", "console", "edge_contracts", "analysis"}
SHARED_CODECS = {"perception.spatial_facts", "perception.rgbd", "ros_adapter.contract"}
SHARED_PLANNING_CODECS = {"ackermann_planner", "grid_corridor", "planner", "route_display", "topological_patrol"}
ROS_ADAPTER_CONTRACTS = {"guarded_survey", "slam_adapter"}
PERCEPTION_BRIDGE_MODULES = {
    "manual_hd_map",
    "mid360_cloud_processor",
    "node",
    "rtk_livo_bridge",
    "semantic_local_bridge",
    "slam_gnss_bridge",
}


def owner(parts, *, as_target=False):
    if not parts:
        return None
    stem = Path(parts[1]).stem if len(parts) >= 2 else ""
    if parts[0] == "perception" and stem in PERCEPTION_BRIDGE_MODULES:
        return "perception.bridge"
    if as_target and parts[0] == "navigation" and stem in SHARED_PLANNING_CODECS:
        return "navigation.planning"
    if as_target and parts[0] == "ros_adapter" and stem in ROS_ADAPTER_CONTRACTS:
        return "ros_adapter.contract"
    if parts[0] in GROUPS:
        # The parent directory also contains shared simulation utilities.
        if len(parts) >= 2 and ROOT.joinpath(*parts[:2]).is_dir():
            return ".".join(parts[:2])
        return None
    if parts[0] in PLUGIN_ROOTS | LAYERS:
        return parts[0]
    return None


def forbidden(source, target):
    if not source or not target or source == target:
        return False
    if source == "edge_contracts":
        return True
    if source == "analysis":
        return target != "edge_contracts"
    if source in {"agent", "console"}:
        return target != "edge_contracts"
    if target == "navigation.planning":
        return source not in {"navigation", "exploration"}
    if target in SHARED_CODECS:
        return False
    return target not in {"agent", "edge_contracts"}


def path_value(expr, names):
    """Evaluate the repository's literal Path(__file__).parents[n] / 'dir' idiom."""
    if isinstance(expr, ast.Name):
        return names.get(expr.id)
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return Path(expr.value)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
        base, suffix = path_value(expr.left, names), path_value(expr.right, names)
        if base is not None and suffix is not None:
            return base / suffix
    if isinstance(expr, ast.Call):
        if ast.unparse(expr.func) in ("str", "Path") and len(expr.args) == 1:
            return path_value(expr.args[0], names)
        if isinstance(expr.func, ast.Attribute) and expr.func.attr in ("resolve", "absolute"):
            return path_value(expr.func.value, names)
    if isinstance(expr, ast.Attribute) and expr.attr == "parent":
        base = path_value(expr.value, names)
        return base.parent if base else None
    if (isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Attribute)
            and expr.value.attr == "parents" and isinstance(expr.slice, ast.Constant)
            and type(expr.slice.value) is int):
        base = path_value(expr.value.value, names)
        if base and 0 <= expr.slice.value < len(base.parents):
            return base.parents[expr.slice.value]
    return None


def violations(relative, source):
    path = ROOT / relative
    package = ".".join(relative.parent.parts)
    layer = owner(relative.parts)
    paths = [path.parent, ROOT]
    names = {"__file__": path}
    aliases = {}
    errors = []

    def check(node, target):
        if forbidden(layer, target):
            errors.append(f"{relative}:{node.lineno} {layer} imports {target}")

    def module(node, name):
        if name.startswith("."):
            name = resolve_name(name, package)
        parts = name.split(".")
        check(node, owner(parts, as_target=True))
        for directory in paths:
            candidate = directory.joinpath(*parts)
            if candidate.is_dir() or candidate.with_suffix(".py").is_file():
                target = owner(candidate.relative_to(ROOT).parts, as_target=True)
                if target != owner(parts, as_target=True):
                    check(node, target)
                if layer == "edge_contracts" and target != layer:
                    errors.append(f"{relative}:{node.lineno} non-contract repository import {name}")
                return
        if layer == "edge_contracts" and parts[0] not in sys.stdlib_module_names:
            errors.append(f"{relative}:{node.lineno} external dependency {name}")

    # Source order captures the imports that follow legacy sys.path adjustments.
    for node in sorted(ast.walk(ast.parse(source)), key=lambda n: getattr(n, "lineno", 0)):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names[target.id] = path_value(node.value, names)
        elif isinstance(node, ast.Import):
            for entry in node.names:
                module(node, entry.name)
                if entry.asname:
                    aliases[entry.asname] = entry.name
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            resolved_base = resolve_name(base, package) if base.startswith(".") else base
            unmatched_symbol = False
            for entry in node.names:
                raw_child = base + ("" if base.endswith(".") else ".") + entry.name
                aliases[entry.asname or entry.name] = raw_child
                child = resolve_name(raw_child, package) if node.level else raw_child
                child_parts = child.split(".")
                if entry.name != "*" and any(
                    d.joinpath(*child_parts).is_dir() or d.joinpath(*child_parts).with_suffix(".py").is_file()
                    for d in paths
                ):
                    module(node, child)
                else:
                    unmatched_symbol = True
                    check(node, owner(child_parts, as_target=True))
            if unmatched_symbol or not node.names:
                module(node, base)
        elif isinstance(node, ast.Call):
            first, dot, tail = ast.unparse(node.func).partition(".")
            func = aliases.get(first, first) + dot + tail
            if func in {"sys.path.append", "sys.path.insert"} and node.args:
                value = path_value(node.args[-1], names)
                if value and value.resolve().is_relative_to(ROOT):
                    directory = value.resolve()
                    check(node, owner(directory.relative_to(ROOT).parts))
                    paths.insert(0, directory)
            elif (func in {"importlib.import_module", "__import__"} and node.args
                  and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                module(node, node.args[0].value)
    return errors


class PackageBoundaries(unittest.TestCase):
    def test_repository_imports(self):
        errors = []
        for folder in sorted(PLUGIN_ROOTS | GROUPS | LAYERS):
            for path in sorted((ROOT / folder).rglob("*.py")):
                if not path.name.startswith("test_") and "tests" not in path.relative_to(ROOT).parts:
                    errors.extend(violations(path.relative_to(ROOT), path.read_text(encoding="utf-8-sig")))
        self.assertEqual([], errors)

    def test_legacy_and_package_import_spellings(self):
        for directory, source in [
            ("analysis", "from agent.kernel import ledger"),
            ("analysis", "from console.server import history"),
            ("agent", "import console.server.observer as observer"),
            ("console/server", "from agent import planning as planner"),
            ("sessions_plugin", "from evidence import public_source"),
            ("perception/rgbd", "from ..camera.frames import raw_frame as decode"),
            ("perception/rgbd", "from .. import camera as cam"),
            ("perception/rgbd", "from perception import camera"),
            ("sessions_plugin", "from importlib import import_module as load\nload('evidence.query')"),
            ("console/server", "import sys as system\nroot = Path(__file__).resolve().parents[2]\n"
                               "system.path.insert(0, str(root / 'agent'))\nfrom tracing import clean_text"),
            ("navigation", "from perception.slam_gnss_bridge import fuse_asymmetric_lidars_to_scan"),
            ("navigation", "from exploration import survey_session"),
            ("navigation", "from ros_adapter import frontier_direct_control"),
            ("agent", "from navigation.tools import wire_times"),
            ("perception/spatial_facts", "from navigation.tools import wire_times"),
            ("console/server", "from collab_eval import service"),
            ("collab_eval", "from console.server import history"),
            ("edge_contracts", "from collab_eval import store"),
            ("edge_contracts", "from skill_consolidator import consolidator"),
            ("agent", "from skill_consolidator import consolidator"),
            ("skill_consolidator", "from console.server import history"),
        ]:
            with self.subTest(source=source):
                self.assertTrue(violations(Path(directory, "fixture.py"), source))


if __name__ == "__main__":
    unittest.main()
