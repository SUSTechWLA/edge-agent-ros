"""Isolated Console and native ROS acceptance using a real LAS occupancy map."""
import hashlib
from http.server import ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import time

from exploration.survey_providers import build_provider_endpoints, Handler as ProvidersHTTP, SurveyProviderHTTP
from exploration.survey_ros import Rover
from exploration.survey_service import Handler as SurveyHTTP
from exploration.survey_session import Survey, register_inprocess_endpoints
from perception.las_field_importer import compile_las_field_map, RealLasFieldTwinData
from tests.system.field_browser_tasks import ROOT, AGENT, TaskInput
from tests.system.known_map_site import Plant
from tests.system.real_field_las_orin_nx_sim import _container_budget, _http_json, _wait_http


START = (-18.2, 28.6, math.pi / 2)
GOAL = (-18.2, 30.6)
RETURN = (-17.8, 28.6)
TERMINAL = {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELED", "REJECTED"}


def run(las_dir, output, work, report, processes):
    import rclpy

    budget, current_memory = _container_budget()
    report["budget"] = budget
    required_budget = {"docker_cpu_limit_cores": 2., "docker_mem_limit_mb": 768.,
                       "docker_swap_limit_mb": 0., "docker_pids_limit": 256}
    if any(budget.get(key) != value for key, value in required_budget.items()):
        raise RuntimeError("incorrect Docker resource envelope")
    assets = work / "map-input"
    values = compile_las_field_map(las_dir, map_id="prelaunch-las", twin_output_dir=assets)
    field = RealLasFieldTwinData(assets)
    raw = values["publication_payload"]
    grid = {**raw["grid"], "frame": "odom"}
    report["las"] = {**field.meta["stats"], "grid_shape": [grid["width"], grid["height"]],
                     "physics_occupancy_sha256": hashlib.sha256(field.occ.tobytes()).hexdigest()}
    if any(field.is_occupied(*point[:2]) for point in (START, GOAL, RETURN)):
        raise RuntimeError("LAS acceptance waypoints must belong to observed free space")
    print("LAS loaded", report["las"]["total_las_points"], flush=True)
    core_db = work / "core.db"
    binary = Path("/opt/edge/install/lib/edge_gateway/edge_realtime_node")
    report["native_sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()

    def spawn(name, command, env=None):
        with (output / f"{name}.log").open("wb") as log:
            processes.append(subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                                              start_new_session=True))

    spawn("realtime", [binary, "--tracking-pose-topic", "/odom", "--ros-args",
         "-p", f"db_path:={core_db}", "-p", "core_http_port:=8190", "-p", "require_scan:=true",
         "-p", "enable_path_action:=true", "-p", "pose_mode:=external",
         "-p", "enable_wheeled_adapter:=false", "-p", "max_linear_mps:=0.28"])
    registry = ROOT / "capabilities/hardware-autonomy/runtime"
    spawn("agent", [sys.executable, "-Bu", ROOT / "agent/service.py"],
          dict(os.environ, EDGE_CONTRACT_DIR=str(work), EDGE_TASK_DIR=str(work / "tasks"),
               EDGE_AGENT_BIND="127.0.0.1", EDGE_PLUGIN_DIR=str(ROOT / "plugins"),
               EDGE_EXTRA_PLUGIN_DIR=str(registry.parent / "tools"), EDGE_SKILL_WORKFLOWS="1",
               EDGE_INSPECT_MAX_COORD_M="150",
               EDGE_CORE_BRIDGE_URL="http://127.0.0.1:8190"))
    rclpy.init()
    plant = Plant(grid, START, field)
    Thread(target=rclpy.spin, args=(plant.node,), daemon=True).start()
    rover = Rover(None, "/prelaunch/semantics", use_sim_clock=False, pose_topic="/odom", map_topic="/map",
                  allow_soft_epoch_reset=True)
    providers = build_provider_endpoints(work / "maps")
    register_inprocess_endpoints("http://127.0.0.1:8138", providers, directory=registry)
    http = SurveyProviderHTTP(("127.0.0.1", 8138), providers, ProvidersHTTP)
    Thread(target=http.serve_forever, daemon=True).start()
    survey = Survey(rover, dict(radius=.22, clearance_margin_m=.07, max_step=.75,
        execution_mode="continuous_path", observed_prefix=True, max_goals=20, max_refocus=2, timeout_s=90,
        area={"aliases": ["外场广场测试区"], "bounds": [-21., 26., -14., 34.]},
        robot_id="las-field-twin", calibration_id="sim.local", environment="simulation"),
        work / "survey.json", registry, AGENT)
    # The aligned test odom frame uses the same metric coordinates as the LAS map.
    # LAS-derived place candidates keep their original unconfirmed state.
    registered = providers["/publish"](dict(map_id="prelaunch-las", operation_id="prelaunch-las/import-v2",
        robot_id="las-field-twin", calibration_id="sim.local", stamp_ns=time.time_ns(), state="PARTIAL",
        reason="LAS field acceptance with co-aligned test odometry", grid=grid, semantic=[]))
    report["map_ref"] = registered["map_ref"]
    survey.register_hd_map({"map_ref": registered["map_ref"], "promote": True})
    survey_http = ThreadingHTTPServer(("127.0.0.1", 8139), SurveyHTTP)
    survey_http.survey = survey
    Thread(target=survey_http.serve_forever, daemon=True).start()

    def tick():
        while rclpy.ok():
            rover.spin()
            survey.tick()

    Thread(target=tick, daemon=True).start()
    browser = TaskInput(work, output, processes)
    _wait_http(AGENT + "/agent/skills")
    _wait_http("http://127.0.0.1:8080/api/state")

    def motions():
        with sqlite3.connect(core_db) as db:
            return db.execute("SELECT mission_id,state FROM missions ORDER BY rowid").fetchall()

    def submit(case, instruction, expected, target=None):
        before = (plant.x, plant.y)
        count = len(motions())
        task_id = browser.submit(case, instruction)
        row = {"case": case, "task_id": task_id, "text": instruction, "expected": expected, "start": before}
        report["tasks"].append(row)
        end = time.monotonic() + 90.
        while time.monotonic() < end:
            task = _http_json("GET", f"{AGENT}/agent/tasks?id={task_id}")
            if task["state"] in TERMINAL:
                break
            time.sleep(.25)
        else:
            raise TimeoutError(f"{case}: {task_id} did not settle")
        pose = (plant.x, plant.y)
        row.update(state=task["state"], provider=task.get("provider"), steps=task.get("steps"),
                   failure=task.get("failure"), finish=pose, motions=motions()[count:],
                   speed=(plant.v, plant.w), contacts=plant.contacts,
                   gateway_receipts=[event for event in plant.events if task_id in str(event.get("operation_id"))])
        if target is not None:
            row["arrival_error_m"] = math.dist(target, pose)
        browser.action(case + "-terminal", action="poll")
        print(case, task_id, row["state"], row.get("arrival_error_m"), flush=True)
        # Keep progressing so a failure in one scenario leaves evidence for the other inputs.
        row["passed"] = (task["state"] == expected and plant.contacts == 0 and
            (row["arrival_error_m"] <= .20 and bool(row["motions"]) and
             any(motion[1] == "SUCCEEDED" for motion in row["motions"]) if target is not None
             else not row["motions"] and math.dist(before, pose) < .005))

    submit("status", "报告机器人当前状态", "SUCCEEDED")
    submit("inspect", "前往 odom 坐标系下的 (-18.2, 30.6) 米，巡检周边环境并汇报传感器状态",
           "SUCCEEDED", GOAL)
    submit("frame-refusal", "前往 map 坐标系下的 (-18.2, 29.0) 米，巡检周边环境并汇报传感器状态", "FAILED")
    submit("return", "前往 odom 坐标系下的 (-17.8, 28.6) 米，巡检周边环境并汇报传感器状态",
           "SUCCEEDED", RETURN)
    report["browser_audit"] = browser.action("ui-audit", action="audit")
    report["trajectory"] = plant.trajectory
    report["container_memory_mib_at_end"] = round(int(current_memory.read_text()) / 2**20, 2)
    report["result"] = "PASS" if all(task["passed"] for task in report["tasks"]) else "FAIL"


def main():
    if os.environ.get("ROS_LOCALHOST_ONLY") != "1" or os.environ.get("EDGE_FIELD_BROWSER") != "1":
        raise SystemExit("field Console accepts only an isolated ROS test with browser evidence enabled")
    output = Path("/out")
    report = {"result": "FAIL", "tasks": []}
    processes = []
    with tempfile.TemporaryDirectory(prefix="field-console-") as folder:
        try:
            run(Path("/field_las"), output, Path(folder), report, processes)
        except Exception as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            (output / "site-result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for process in reversed(processes):
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
            for process in reversed(processes):
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=4)
    sys.exit(0 if report["result"] == "PASS" else 1)


if __name__ == "__main__":
    main()
