"""Run the five SDD-090 stages against a single isolated Agent/Core SQLite session."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]


def wait_for(read, predicate, timeout=28):
    deadline = time.monotonic()+timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = read()
        except (OSError, URLError) as err:
            last = str(err)
        else:
            if predicate(last):
                return last
        time.sleep(.17)
    raise AssertionError(f"Timed out at line {predicate.__code__.co_firstlineno}: {str(last)[:2100]}")


def run_site(base, report, stack, browser_driver):
    def http(path, value=None):
        data = json.dumps(value).encode() if value is not None else None
        with urlopen(Request(base+path, data=data, headers={"Content-Type":"application/json"}), timeout=6) as resp:
            return json.load(resp)
    def facts():
        return http("/fixture/facts")
    def control(**options):
        return http("/fixture/control", options)
    def task(key, expected):
        terminal = {"SUCCEEDED","BLOCKED","FAILED","RECOVERY_REQUIRED"}
        result = wait_for(lambda:http("/agent/tasks?id="+key), lambda row:row["state"] in terminal, 65)
        assert result["state"] == expected, (result["state"], result["detail"], key)
        return result
    wait_for(facts, lambda f:f["valid_pose"], 150)
    node = subprocess.Popen(["node", str(ROOT/"tests/system"/browser_driver), base],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    def close_driver():
        node.stdin.close()
        try:
            node.wait(timeout=3)
        except subprocess.TimeoutExpired:
            node.kill()
            node.wait()
    stack.callback(close_driver)
    def browser(action, **options):
        node.stdin.write(json.dumps(dict(action=action, **options))+"\n")
        node.stdin.flush()
        line = node.stdout.readline()
        assert line, "browser driver exited"
        reply = json.loads(line)
        assert reply["ok"], reply
        return reply
    def read_motion(reply):
        motion = reply["motion"]
        if browser_driver=="known_map_cdp_driver.mjs":
            rows = reply["motion_rows"]
            assert len(rows)==3 and all(rows), rows
            motion = {**motion,"visible_rows":rows}
        return motion
    def bind(publication, label, index):
        rows = sorted((r for r in publication["landmarks"] if r["name"] == label), key=lambda r:r["anchor"][0])
        assert len(rows) == 2
        ref = publication["map_ref"]
        return {"entity_id":rows[index]["entity_id"],"label":label,"map_id":ref["id"],"map_revision":ref["revision"]}
    def stage(n, **data):
        report["stages"].append(dict(stage=n, **data))
        print("PASS stage", n, flush=True)

    before = facts()
    report["native_sha256"] = before["native_sha256"]
    assert not before["tasks"] and not before["motions"]
    user_query = "去最近的消防栓有多远？"
    first = task(browser("submit", text=user_query)["task_id"], "SUCCEEDED")
    step, = first["steps"]
    receipt = step["evidence"]
    assert first["provider"] == "local" and step["tool"] == "preview_survey_route"
    assert receipt["destination"]["entity_id"] == bind(before,"消防栓",0)["entity_id"]
    assert receipt["planned_length_m"] > 0 and len(receipt["planned_path"]) >= 2
    assert receipt["start_pose"]["xy"]==before["pose"] and before["pose"] != [0.,0.]
    assert not receipt["motion_dispatched"] and not facts()["motions"] and not facts()["model_requests"]
    stage(1, task_id=first["id"], provider=first["provider"], tool=step["tool"], evidence=receipt,
          model_requests=0, core_motion_submissions=0)
    blocked = []
    for mode in ("missing","wrong"):
        control(pose=mode)
        wait_for(facts, lambda f: not f["valid_pose"] and (mode=="missing" or "frame" in str(f["observation_issue"])))
        submitted = browser("submit",text=user_query)
        issued, = [r for r in submitted["requests"] if r["method"]=="POST" and r["path"]=="/agent/tasks"]
        assert issued["status"]==202 and submitted["task_id"]==issued["body"]["id"], submitted
        req = task(issued["body"]["id"], "BLOCKED")
        assert not req["steps"][0].get("evidence", {}).get("planned_path")
        code = "pose_unavailable" if mode=="missing" else "frame_mismatch"
        assert code in str(req["events"]) and "试算起点" in req["detail"], (mode,code,req["detail"],req["events"][-1],facts()["observation_issue"])
        blocked.append(dict(fault=mode,task_id=req["id"],detail=req["detail"],code=code,sensor_issue=facts()["observation_issue"]))
    assert not facts()["motions"]
    control(pose="fresh")
    wait_for(facts,lambda f:f["valid_pose"])
    stage(2, blocked=blocked, core_motion_submissions=0)

    door = bind(before,"门",1)
    clicked = browser("pick",entity_binding=door)
    if browser_driver=="known_map_cdp_driver.mjs":
        report["browser"]=clicked["browser"]
        assert any(c.get("trusted") and c.get("entity_id")==door["entity_id"] for c in clicked["clicks"])
    current = control(revision="R2")
    assert door["map_revision"] != current["map_ref"]["revision"]
    refused = task(browser("submit")["task_id"], "BLOCKED")
    assert refused["entity_binding"] == door and "map_revision_changed" in str(refused)
    assert not facts()["motions"]
    target = bind(current,"消防栓",1)
    ambiguity = None
    if browser_driver=="known_map_cdp_driver.mjs":
        ambiguity = task(browser("submit",text="去消防栓")["task_id"], "BLOCKED")
        assert ambiguity["presentation"]["kind"]=="ambiguous" and not facts()["motions"]
        picked = browser("candidate",entity_binding=target)
        lost = browser("submit",drop_response=True)
    else:
        picked = browser("pick",entity_binding=target)
        lost = browser("submit",drop_response=True)
    post, = [r for r in lost["requests"] if r["method"]=="POST" and r["path"]=="/agent/tasks"]
    key = post["body"]["id"]
    if browser_driver=="known_map_cdp_driver.mjs":
        assert any(c.get("trusted") and c.get("entity_id")==target["entity_id"] for c in picked["clicks"])
    assert lost["pending_id"] == key and post["status"]==202 and post["body"]["entity_binding"]==target
    refreshed = browser("reload",offline_lookup=True)
    assert refreshed["pending_id"]==key and any(r.get("status")==503 and key in r["path"] for r in refreshed["requests"])
    takeover = browser("submit",text=post["body"]["text"],offline_lookup=False)
    if browser_driver=="known_map_cdp_driver.mjs":
        assert any(i["trusted"] and i["text"]==post["body"]["text"] for i in takeover["inputs"])
    assert takeover["task_id"]==key and takeover["pending_id"] is None, takeover
    assert not any(r["method"]=="POST" for r in takeover["requests"])
    assert any(key in r["path"] and r["status"]==200 for r in takeover["requests"])
    driving = wait_for(facts,lambda f: len(f["motions"])==1 and abs(f["velocity"][0])>.06)
    expected_ids = {key,first["id"],refused["id"],*(r["task_id"] for r in blocked)}
    if ambiguity:
        expected_ids.add(ambiguity["id"])
    assert {x[0] for x in driving["tasks"]} == expected_ids
    assert http("/agent/tasks?id="+key)["entity_binding"]==target
    stage(3, task_id=key, old_selection=door,old_prompt=clicked["draft"], blocked_task=refused["id"],
          blocked_detail=refused["detail"], blocked_code="map_revision_changed", blocked_motion_submissions=0, accepted_selection=target,
          post=post, reload_requests=refreshed["requests"], recovery_requests=takeover["requests"],
          task_ids=driving["tasks"], core_missions=driving["motions"], door_clicks=clicked.get("clicks"),
          ambiguity_task=ambiguity["id"] if ambiguity else None, candidate_text=picked["draft"],
          hydrant_clicks=picked.get("clicks"), retyped_input=takeover.get("inputs"))

    leg = driving["motions"][0][0]
    def odom(data,fresh=True):
        return dict(fresh=fresh,stamp_s=time.time(),data=data)
    wait_for(lambda:read_motion(browser("poll")), lambda r:r["legId"]==leg and r["liveOdometryStatus"]=="moving")
    control(odom=odom(dict(v=.35,w=.08)))
    pause = browser("pause",task_id=key)
    move = read_motion(pause)
    assert pause["task_state"]=="PAUSED" and move["dispatchStatus"]=="paused"
    assert move["motionStatus"]=="moving" and move["speedMps"]==.35 and move["yawRateRadS"]==.08 and not move["stopWitness"]
    assert move["liveOdometryStatus"]=="moving" and move["operationWitnessStatus"]=="unknown" and move["legId"]==leg, move
    readings = {"moving":move}
    for name, sample in (("instant_zero", odom(dict(v=0.,w=0.))),("missing_w",odom(dict(v=0.))),
                         ("stale",odom(dict(v=0.,w=0.),False))):
        control(odom=sample)
        read = read_motion(browser("poll"))
        assert read["dispatchStatus"]=="paused" and read["motionStatus"]!="stopped", read
        assert read["speedMps"] == (0. if name=="instant_zero" else None)
        assert read["liveOdometryStatus"]==("low" if name=="instant_zero" else "unknown")
        readings[name]=read
        if name=="instant_zero":
            assert not read["stopWitness"] and read["operationWitnessStatus"]=="unknown"
            current_facts=facts()
            assert not any(r["operation_id"]==leg+"/waypoint/1" for r in current_facts["receipts"]), "Gateway already settled the leg"
            readings["core_at_zero"]=current_facts["motions"]
    control(odom=None)
    witnessed = wait_for(lambda:read_motion(browser("poll")), lambda r:r["motionStatus"]=="stopped")
    assert witnessed["legId"]==leg and witnessed["stopWitness"]["operation_id"]==leg
    assert witnessed["liveOdometryStatus"]=="low" and witnessed["operationWitnessStatus"]=="verified"
    stage(4, task_id=key, readings=readings, stop_confirmed=witnessed)
    resumed = browser("resume",task_id=key)
    assert resumed["task_id"]==key
    final = task(key,"SUCCEEDED")
    # Core terminal state, the Console authority heartbeat and the Survey receipt are
    # independently published. Allow the UI to observe their natural convergence.
    done = wait_for(lambda: browser("poll"), lambda r: r["task_id"] == key and
                    r["task_state"] == "SUCCEEDED" and r["motion"]["motionStatus"] == "stopped")
    finish = facts()
    step, = final["steps"]
    evidence = step["evidence"]
    dest = evidence["destination"]
    witness = evidence["stop_witness"]
    marker, = (r for r in current["landmarks"] if r["entity_id"]==target["entity_id"])
    mission = http("/api/exploration-mission?task_id="+key)["mission"]
    assert done["task_state"]=="SUCCEEDED" and final["entity_binding"]==target and evidence["entity_binding"]==target
    assert dest["entity_id"]==target["entity_id"] and evidence["map_ref"]==current["map_ref"]
    path=mission["global_path"]
    assert path["map_ref"]==current["map_ref"] and math.dist(path["points"][-1],marker["entrance_pose"][:2])<.001
    err=math.dist(finish["pose"],marker["entrance_pose"][:2])
    assert err<=.12 and math.dist(driving["pose"],finish["pose"])>.5 and finish["velocity"]==[0.,0.]
    assert witness["task_id"]==key and witness["tool_operation_id"]==step["operation_id"]
    assert len(finish["motions"])==2 and finish["motions"][-1]==[witness["operation_id"],"SUCCEEDED"]
    assert [r[0] for r in finish["tasks"]] == [r[0] for r in driving["tasks"]] and not finish["model_requests"]
    gateway, = (r for r in finish["receipts"] if r["event_id"]==witness["event_id"])
    assert gateway["operation_id"]==witness["gateway_operation_id"] and gateway["data"]["stop_evidence"]["quiet_samples"]>=3
    assert gateway["code"]=="navigation.arrived" and done["motion"]["motionStatus"]=="stopped"
    stage(5, task_id=key, state=final["state"], provider=final["provider"], binding=target,
          destination=dest, route=path, entrance=marker["entrance_pose"], measured_endpoint=finish["pose"],
          error_m=err, gateway_receipts=finish["receipts"], measured_trajectory=finish["trajectory"],
          core_missions=finish["motions"], final_witness=witness, ui_motion=read_motion(done))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="edge-rover-local:sdd077-orin")
    parser.add_argument("--prebuilt", action="store_true", help="use image Core/Gateway instead of rebuilding the checkout")
    parser.add_argument("--browser-driver", choices=("chromium","vm"), default="chromium",
                        help="Chromium uses the installed browser (CHROME_PATH can override discovery)")
    parser.add_argument("--output", type=Path, required=True)
    args=parser.parse_args()
    def docker(*command):
        return subprocess.check_output(["docker",*command],text=True,encoding="utf-8",errors="replace").strip()
    revision=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    browser_driver="known_map_cdp_driver.mjs" if args.browser_driver=="chromium" else "known_map_browser.mjs"
    report=dict(sdd="SDD-090",source_commit=revision,image_id=docker("image","inspect","--format","{{.Id}}",args.image),
        current_cpp_build=not args.prebuilt, ui=args.browser_driver, browser_driver=browser_driver,
        plant="ROS twist integration with independent production Core, Gateway, Survey and HTTP Agent", stages=[])
    build=("mkdir /tmp/ws && cd /tmp/ws && colcon build --base-paths /work/src/edge_core /work/src/edge_gateway "
           "--merge-install --cmake-args -DCMAKE_BUILD_TYPE=Release && source /tmp/ws/install/setup.bash && "
           "export KNOWN_MAP_INSTALL=/tmp/ws/install && ") if not args.prebuilt else ""
    command=("source /opt/edge/install/setup.bash && "+build+"cd /work && "
             "export PYTHONPATH=/work:/work/agent:/work/console/server:$PYTHONPATH && exec /usr/bin/python3 -B tests/system/known_map_site.py")
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with ExitStack() as stack:
        container=docker("run","-d","--workdir","/work","-p","127.0.0.1::8170",
            "-e","ROS_LOCALHOST_ONLY=1","-e","ROS_DOMAIN_ID=174","-v",f"{ROOT}:/work:ro",
            "--entrypoint","bash",args.image,"-c",command)
        stack.callback(docker,"rm","-f",container)
        try:
            run_site("http://"+docker("port",container,"8170/tcp"),report,stack,browser_driver)
            report["result"]="PASS"
        except Exception as error:
            report.update(result="FAIL",failure=str(error))
            print(docker("logs","--tail","40",container),file=sys.stderr)
            raise
        finally:
            files = ["agent/service.py", "agent/planning.py", "agent/kernel/ledger.py","agent/kernel/worker.py",
                     "agent/kernel/task_facts.py","edge_contracts/invoke.py","edge_contracts/descriptor.py",
                     "edge_contracts/scene_graph.py","exploration/survey_session.py","exploration/survey_service.py",
                     "exploration/survey_semantic.py","exploration/survey_providers.py",
                     "exploration/survey_ros.py","console/server/exploration_mission.py","console/server/main.py",
                     "console/server/observer.py","console/web/app.js","console/web/task-result-workbench.js",
                     "console/web/index.html","console/web/plugin-host.js","console/web/plugins/manifest.json","console/web/cockpit.js",
                     "edge_contracts/task_presentation.py","edge_contracts/core_bridge.py","edge_contracts/skill_workflow.py",
                     "src/edge_core/src/core_node.cpp","src/edge_core/src/core_http_bridge.hpp",
                     "console/web/cockpit-semantics.js","console/web/monitor-roam-atlas.js",
                     "capabilities/hardware-autonomy/tools/navigate-survey-place.json",
                     "capabilities/hardware-autonomy/tools/preview-survey-place.json",
                     "plugins/skills/semantic-navigation.skill.json","tests/system/"+browser_driver,
                     "tests/system/known_map_site.py","tests/system/known_map_acceptance.py"]
            if args.browser_driver=="chromium":
                files.append("tests/system/chromium_cdp.mjs")
            report["source_sha256"]={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in files if (ROOT/name).is_file()}
            args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(args.output)


if __name__=="__main__":
    main()
