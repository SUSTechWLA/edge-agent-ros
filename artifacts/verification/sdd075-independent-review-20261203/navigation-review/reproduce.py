"""Read-only review, no hardware or cloud calls. Requires the existing SDD-075 simulation image.

From the repository root (PowerShell 7):
  ./scripts/project-python.ps1 artifacts/verification/sdd075-independent-review-20261203/navigation-review/reproduce.py
Use --output <path> to save the JSON. Inputs are synthetic; child RSS is one idle sample, not a peak.
"""
import argparse
import ast
import hashlib
import inspect
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve()
ROOT = HERE.parents[4]
SIM = "tests/system/outdoor_reloc_end_to_end_sim.py"
BRIDGE = "perception/slam_gnss_bridge.py"
COMPOSE = "compose/hardware-autonomy.yaml"
ORIGINAL = "artifacts/verification/sdd075-outdoor-gnss-reloc-20261203/summary.json"
SOURCES = (SIM, BRIDGE, COMPOSE, ORIGINAL, "edge_contracts/gnss_relocalization.py", "exploration/survey_session.py")


def synthetic_plans():
    sys.path.insert(0, str(ROOT))
    from edge_contracts.gnss_relocalization import plan_relocalization_bootstrap_vector
    unknown = dict(width=60, height=60, resolution=.1, origin=[-3.,-3.,0.], cells=[-1]*3600)
    sparse = [None]*360
    sparse[180] = 10.
    origin = dict(odom_x=0., odom_y=0., odom_yaw=0.)
    cases = {"all_unknown_one_front_ray": (sparse, unknown),
             "all_unknown_no_scan": (None, unknown),
             "known_free_long_returns": ([10.]*360, dict(unknown,cells=[0]*3600)),
             "short_returns_obstructed": ([.15]*360, dict(unknown,cells=[0]*3600))}
    return {key:plan_relocalization_bootstrap_vector(**origin,scan_ranges=scan,grid_dict=grid)
            for key,(scan,grid) in cases.items()}


def wiring():
    import yaml
    services = yaml.safe_load((ROOT/COMPOSE).read_text(encoding="utf-8"))["services"]
    field = services["slam-gnss-bridge"]["command"]
    sim_tree = ast.parse((ROOT/SIM).read_text(encoding="utf-8"))
    sim_fn = next(n for n in ast.walk(sim_tree) if isinstance(n,ast.FunctionDef) and n.name=="launch_bridge")
    cli = next(n.value for n in ast.walk(sim_fn) if isinstance(n,ast.Assign) and
               any(isinstance(t,ast.Name) and t.id=="cmd" for t in n.targets))
    sim = [n.value if isinstance(n,ast.Constant) else None for n in cli.elts]
    bridge_tree = ast.parse((ROOT/BRIDGE).read_text(encoding="utf-8"))
    flag = "--republish-pose-topic"
    setting = next(n for n in ast.walk(bridge_tree) if isinstance(n,ast.Call) and n.args and
                   isinstance(n.args[0],ast.Constant) and n.args[0].value==flag)
    default = next(ast.literal_eval(k.value) for k in setting.keywords if k.arg=="default")
    def expand_default(arg):
        return re.sub(r"\$\{[^}:]+:-([^}]*)\}",r"\1",arg)
    def arguments(argv):
        return {"odom_input":expand_default(argv[argv.index("--odom-topic")+1]),
                "republish_output":expand_default(argv[argv.index(flag)+1]) if flag in argv else default}
    result = {"field_bridge_default":arguments(field), "simulation_bridge":arguments(sim),
              "field_control_remaps":{name:expand_default(next(a for a in services[name]["command"]
                                                               if a.startswith("/odom:="))) for name in ("core","gateway")}}
    result["same_tracking_chain"] = result["field_bridge_default"] == result["simulation_bridge"]
    return result


def proc_row(pid):
    base = Path("/proc")/str(pid)
    stat = (base/"stat").read_text().split(") ",1)[1].split()
    rss_pages = int((base/"statm").read_text().split()[1])
    return {"pid":pid, "ppid":int(stat[1]), "name":(base/"comm").read_text().strip(),
            "exe":str((base/"exe").resolve()), "rss_mib":round(rss_pages*os.sysconf("SC_PAGE_SIZE")/(1024**2),2)}


def probe_service(package):
    executable = package+"_node"
    cmd = ["ros2","run",package,executable]
    if package=="edge_core":
        cmd += ["--ros-args","-p","db_path:=/tmp/review-core.sqlite"]
    with subprocess.Popen(cmd,start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE) as proc:
        try:
            deadline = time.monotonic()+8
            while time.monotonic()<deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"{package} exited before observation: {proc.stderr.read(1200)!r}")
                children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
                for child in children:
                    if Path(f"/proc/{child}/exe").resolve().name == executable:
                        time.sleep(.25)
                        return {"sampler_pid":proc.pid,"launcher":proc_row(proc.pid),"actual_node":proc_row(int(child))}
                time.sleep(.05)
            raise RuntimeError(f"{package} child was not observed")
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid,signal.SIGTERM)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid,signal.SIGKILL)
                proc.wait(timeout=2)


def container_result():
    from ros2run.api import run_executable
    original = json.loads((ROOT/ORIGINAL).read_bytes())["orin_nx_resource_and_framerate_telemetry"]
    monitor_tree = ast.parse((ROOT/SIM).read_text(encoding="utf-8"))
    monitor = next(n for n in ast.walk(monitor_tree) if isinstance(n,ast.FunctionDef) and n.name=="_monitor_orin_nx_resources")
    visible = ast.unparse(monitor)
    return {
        "schema_version":1,
        "synthetic_planning_inputs":{"pose_xy_yaw":[0,0,0],"grid_size":[60,60],"grid_resolution_m":.1,
             "grid_origin_xy_yaw":[-3,-3,0],"unknown_cell":-1,"sparse_scan_beams":360,
             "sparse_scan_valid_ray":{"index":180,"range_m":10},"calls_dispatch":False},
        "plans":synthetic_plans(), "control_pose_wiring":wiring(),
        "isolated_process_probe":{"architecture":platform.machine(),"ros_distro":os.environ["ROS_DISTRO"],
             "ros2run_executes_subprocess": "subprocess.Popen" in inspect.getsource(run_executable),
             "original_sampler_reads_launcher_pid":"pid = proc.pid" in visible and "/proc/{pid}/statm" in visible,
             "cgroup_v2":{f:(Path("/sys/fs/cgroup")/f).read_text().strip() for f in
                          ("cpu.max","memory.max","memory.swap.max","pids.max") if (Path("/sys/fs/cgroup")/f).exists()},
             "nodes":{n:probe_service(n) for n in ("edge_core","edge_gateway")},
             "observation":"Separate idle launches; only parent-child identity and sample attribution are compared."},
        "original_report_values":{"mean_services_cpu_cores":original["mean_services_cpu_cores"],
             "core_peak_rss_mib":original["per_service_peak_rss_mb"]["edge_core"],
             "gateway_peak_rss_mib":original["per_service_peak_rss_mb"]["edge_gateway"]},
        "source_sha256":{name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in SOURCES}}


def main():
    p = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--image",default="edge-rover-local:sdd075-sim")
    p.add_argument("--output",type=Path)
    p.add_argument("--container",action="store_true",help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.container:
        result = container_result()
    else:
        image = json.loads(subprocess.check_output(["docker","image","inspect",args.image]))[0]
        relative = HERE.relative_to(ROOT).as_posix()
        cmd = ["docker","run","--rm","--pull=never","--network","none","--ipc","private","--read-only",
               "--cpus","3.5","--memory","2048m","--memory-swap","2048m","--pids-limit","512",
               "--tmpfs","/tmp","--cap-drop","ALL","-e","ROS_DOMAIN_ID=159","-e","ROS_LOCALHOST_ONLY=1",
               "-e","ROS_HOME=/tmp/ros","-e","ROS_LOG_DIR=/tmp/ros/log","-e","PYTHONDONTWRITEBYTECODE=1",
               "--mount",f"type=bind,source={ROOT},target=/workspace,readonly","-w","/workspace",
               "--entrypoint","/bin/bash",image["Id"],"-c",
               'source /opt/ros/"$ROS_DISTRO"/setup.bash && source /opt/edge/install/setup.bash && exec python3 -B "$1" --container',
               "navigation-review",relative]
        result = json.loads(subprocess.check_output(cmd,timeout=55))
        result["docker_image"] = {"requested_tag":args.image,"id":image["Id"],"platform":image["Os"]+"/"+image["Architecture"]}
    wire = json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+"\n"
    if args.output:
        args.output.write_text(wire,encoding="utf-8")
    else:
        print(wire,end="")


if __name__=="__main__":
    main()
