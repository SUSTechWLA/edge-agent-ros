"""Exercise the real ROS guard and adapter in a network-isolated container with fake native devices."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main():
    if (os.environ.get("ROS_DOMAIN_ID") != "154" or set(os.listdir("/sys/class/net")) != {"lo"}
            or not os.path.ismount("/guard-state")):
        raise RuntimeError("requires a disposable network-none container, domain 154 and tmpfs /guard-state")
    import rclpy
    from geometry_msgs.msg import Twist
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String
    from navigation.view_motion_site import ViewLedger, deploy_profile
    from ros_adapter import guarded_survey as contract

    root = Path(tempfile.mkdtemp())
    profile = root/"sensors.json"
    profile.write_text(json.dumps({"environment":"hardware","view_tracking":{
        "forward_limit_mps":.18,"reverse_limit_mps":.14,"yaw_limit_radps":.25}}))
    state = {"locked":True,"raw":Twist(),"selected":Twist(),"max_v":0.,"outputs":[],"body":"","guard":"",
             "case":"boot","heartbeat":"idle","wire":"","stops":0}
    class Status(BaseHTTPRequestHandler):
        def do_GET(self):
            data = json.dumps({"ok":True,"takeover":{"estop":state["locked"],"active":False},
                               "control":{"active":False}}).encode()
            self.send_response(200)
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def log_message(self,*args):
            pass
    http = ThreadingHTTPServer(("127.0.0.1",0), Status)
    threading.Thread(target=http.serve_forever,daemon=True).start()
    os.environ.update(EDGE_MOTION_SITE="hardware_calibration/lingao",EDGE_CAL_ATTENDED_MOTION="1",
                      EDGE_HW_MOTION_OWNER="survey",EDGE_CALIBRATION_PROFILE=str(profile),
                      EDGE_CAL_HMI_STATUS_URL=f"http://127.0.0.1:{http.server_port}/api/status")
    rclpy.init()
    names = ("vehicle_mode_mux","vehicle_web_remote","lingao_base_driver","edge_lingao_perimeter_bridge",
             "edge_gateway","edge_core","isolated_survey_witness")
    mux,hmi,driver,scanner,gateway,core,witness = nodes = [rclpy.create_node(n) for n in names]
    executor = rclpy.executors.SingleThreadedExecutor()
    for node in nodes:
        executor.add_node(node)
    mux.create_subscription(Twist,"/cmd_vel",lambda m:state.update(raw=m),1)
    selected = mux.create_publisher(Twist,"/mode_mux/selected_cmd_vel",1)
    hmi.create_subscription(Twist,"/mode_mux/selected_cmd_vel",lambda m:state.update(selected=m),1)
    def native_stop(m):
        if m.data == "stop":
            state.update(locked=True,stops=state["stops"]+1)
    hmi.create_subscription(String,"/stop_cmd_vel",native_stop,10)
    safe = hmi.create_publisher(Twist,"/cmd_vel_safe",1)
    driver.create_subscription(Twist,"/cmd_vel_safe",lambda m:state["outputs"].append(
        (time.monotonic(),m.linear.x,m.angular.z,state["case"])),1)
    odom = driver.create_publisher(Odometry,"/lingao/odom",1)
    perimeter = scanner.create_publisher(LaserScan,"/fixed/perimeter_scan",1)
    scan_source = scanner.create_publisher(LaserScan,"/scan",1)
    control = gateway.create_publisher(String,contract.BODY_COMMAND,5)
    heartbeat = core.create_publisher(String,contract.HEARTBEAT,5)
    witness.create_subscription(String,contract.BODY_STATE,lambda m:state.update(body=m.data),5)
    witness.create_subscription(String,contract.GUARD_STATE,lambda m:state.update(guard=m.data),5)
    def frame():
        stamp = driver.get_clock().now().to_msg()
        m=Odometry(); m.header.stamp=stamp; m.header.frame_id="odom"; m.child_frame_id="base_foot"
        m.pose.pose.orientation.w=1.; odom.publish(m)
        scan=LaserScan(); scan.header.stamp=stamp;scan.header.frame_id="fixture_clearance"
        scan.angle_min=-math.pi;scan.angle_increment=2*math.pi/360;scan.range_min=.12;scan.range_max=16.
        scan.ranges=[2.]*360;perimeter.publish(scan);scan_source.publish(scan)
        selected.publish(state["raw"]);safe.publish(Twist() if state["locked"] else state["selected"])
        heartbeat.publish(String(data=state["heartbeat"]))
        if state["wire"]:
            control.publish(String(data=state["wire"]))
    witness.create_timer(.035,frame)
    thread = threading.Thread(target=executor.spin,daemon=True);thread.start()
    workers=[]
    ledger = ViewLedger(root,"isolated-survey-boot")
    ledger.install(deploy_profile(), owner_locked=True)
    def until(predicate, timeout=6):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if predicate():return
            if any(p.poll() is not None for p in workers):
                raise AssertionError(f"actor exited: {[(p.args,p.returncode) for p in workers]}")
            time.sleep(.02)
        raise AssertionError(f"timeout in {state['case']}: guard={state['guard']}, body={state['body']}")
    def rearm(tag):
        until(lambda:state["guard"]=="estop" and bool(state["body"]))
        time.sleep(.5)
        ledger.set_operator_lock("task-a","lock-"+tag,"field_maintenance")
        clearance=ledger.clear_operator_lock("task-a",time.time_ns())
        state["locked"]=False
        until(lambda:state["guard"]=="blocked")
        time.sleep(2.1)
        reply=ledger.rearm_hardware_guard("task-a",clearance["confirmed_at_ns"],"rearm-"+tag)
        assert reply["rearmed"],reply
        until(lambda:state["guard"]=="ready" and " ready " in state["body"])
    def open_grant():
        version,boot,epoch,phase,_ = state["body"].split()
        assert phase=="ready"
        prefix=f"{version} {boot} {epoch} gw-witness"
        state["wire"]=prefix+" open"
        until(lambda:state["body"].endswith("held gw-witness"))
        return prefix
    def drive(prefix,task,case,span=.7):
        state.update(case=case,heartbeat=task+"/leg/2/waypoint/1")
        start=len(state["outputs"]);end=time.monotonic()+span
        while time.monotonic()<end:
            state["wire"]=prefix+f" drive {time.monotonic_ns()} .45 .60"
            time.sleep(.025)
        return [(v,w) for _,v,w,_ in state["outputs"][start:]]
    try:
        workers.append(subprocess.Popen([sys.executable,"-m","navigation.view_motion_site","guard"]))
        workers.append(subprocess.Popen([sys.executable,"-m","ros_adapter.edge_adapter_wheeled","--body-runtime",
                                        "--guarded-survey","--mode","attended_survey","--odom-topic","/lingao/odom"]))
        rearm("first"); prefix=open_grant()
        assert not any(v or w for v,w in drive(prefix,"other","foreign"))
        allowed=drive(prefix,"task-a","authorized")
        assert any(v>0 and w>0 for v,w in allowed) and all(abs(v)<=.18 and abs(w)<=.25 for v,w in allowed)
        state.update(wire="",heartbeat="idle",case="lease_timeout")
        until(lambda:state["locked"] and state["guard"]=="estop")
        until(lambda:len(state["outputs"])>=3 and all(v==w==0. for _,v,w,_ in state["outputs"][-3:]))
        rearm("second"); state.update(wire=prefix+" drive 999999999999999 0.1 0.0",heartbeat="task-a/leg/2/waypoint/1")
        stale_start=len(state["outputs"]);time.sleep(.45)
        assert not any(v or w for _,v,w,_ in state["outputs"][stale_start:])
        state["wire"]="";prefix=open_grant()
        assert any(v>0 for v,w in drive(prefix,"task-a","guard_death"))
        dead=workers.pop(0);dead.kill();dead.wait(timeout=4)
        # Keep sending original, fresh, increasing gateway commands. This isolates loss of
        # the guard from the separate 250 ms command watchdog already exercised above.
        drive(prefix,"task-a","guard_dead_with_live_gateway",.65)
        until(lambda:state["locked"])
        print(json.dumps({"passed":True,"network":"none","domain":154,"foreign_task_writes":0,
                          "max_authorized_mps":max(v for v,w in allowed),"max_authorized_radps":max(w for v,w in allowed),
                          "lease_timeout_latched":True,"stale_epoch_writes":0,"guard_death_latched":True}))
    finally:
        for p in workers:
            p.terminate()
        for p in workers:
            try:p.wait(timeout=3)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        executor.shutdown();thread.join(2)
        for node in nodes:node.destroy_node()
        rclpy.shutdown();http.shutdown();ledger.close()


def core_ledger(binary):
    """Verify idle is an affirmative signal from the real Core, including restart recovery."""
    if os.environ.get("ROS_DOMAIN_ID") != "154" or set(os.listdir("/sys/class/net")) != {"lo"}:
        raise RuntimeError("requires disposable network-none ROS domain 154")
    import rclpy
    from edge_interfaces.srv import SubmitMission, GetMission
    from geometry_msgs.msg import Point
    from std_msgs.msg import String
    rclpy.init()
    node = rclpy.create_node("isolated_ledger_consumer")
    data = []
    node.create_subscription(String, "/edge/active_operation", lambda m: data.append(m.data), 5)
    submit = node.create_client(SubmitMission, "/edge/submit_mission")
    lookup = node.create_client(GetMission, "/edge/get_mission")
    db = Path(tempfile.mkdtemp()) / "core.sqlite"
    cmd = [binary, "--ros-args", "-p", "attest_idle_ledger:=true", "-p", f"db_path:={db}"]
    def wait(predicate):
        deadline = time.monotonic() + 9.
        while not predicate() and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=.035)
        assert predicate(), "Core did not return the expected ledger state"
    p = subprocess.Popen(cmd)
    try:
        wait(lambda: data.count("idle") >= 3 and submit.service_is_ready())
        op = "isolated/leg/1"
        call = submit.call_async(SubmitMission.Request(mission_id=op, waypoints=[Point(x=1.)]))
        wait(call.done)
        assert call.result().accepted
        wait(lambda: data.count("occupied") >= 3)
        p.kill()
        p.wait(timeout=4)
        data.clear()
        p = subprocess.Popen(cmd)
        wait(lambda: data.count("occupied") >= 5 and lookup.service_is_ready())
        status = lookup.call_async(GetMission.Request(mission_id=op))
        wait(status.done)
        assert status.result().state == "RECOVERY_REQUIRED" and "idle" not in data
        print(json.dumps({"passed": True, "empty_ledger": "idle", "active_ledger": "occupied",
                          "restarted_unsettled_ledger": status.result().state, "false_idle": False}))
    finally:
        p.terminate()
        p.wait(timeout=5)
        node.destroy_node()
        rclpy.shutdown()


if __name__=="__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--core":
        core_ledger(sys.argv[2])
    else:
        main()
