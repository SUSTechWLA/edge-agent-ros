"""Isolated ROS Humble and original lock-owner HTTP integration for SDD-059 AC-48."""
import json, os, threading, time, tempfile
from pathlib import Path
if (not Path("/.dockerenv").is_file() or os.environ.get("ROS_DOMAIN_ID") != "96"
        or {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"} or Path("/dev/lingao").exists()):
    raise RuntimeError("requires offline Docker, private IPC, test domain and synthetic devices")
from nav_msgs.msg import Odometry
from navigation.view_motion_site import ViewLedger, _start_lock_http
import rclpy
from rclpy.executors import SingleThreadedExecutor
from geometry_msgs.msg import Twist
from std_msgs.msg import String
from sensor_msgs.msg import LaserScan
from navigation import view_motion_actors as actors
import subprocess, sys, urllib.request, urllib.error
hmi=subprocess.Popen([sys.executable,"-B",sys.argv[1],"--host","127.0.0.1"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
os.environ['EDGE_CAL_HMI_STATUS_URL']='http://127.0.0.1:7070/api/status'
rclpy.init()
spin=SingleThreadedExecutor()
def node(name):
    n=rclpy.create_node(name)
    spin.add_node(n)
    return n
mux=node("vehicle_mode_mux")
remote=node("site_status_fixture")
base=node("lingao_base_driver")
actor=node("fixed_view_executor")
selected=mux.create_publisher(Twist,"/mode_mux/selected_cmd_vel",10)
release=remote.create_publisher(String,"/stop_cmd_vel",10)
source=actor.create_publisher(Twist,"/edge/calibration/cmd_vel_proposal",1)
scan_topic=json.load(open(os.environ["EDGE_CALIBRATION_PROFILE"]))["capture_navigation"]["perimeter_scan_topic"]
scans=actor.create_publisher(LaserScan,scan_topic,1)
odom_pub=base.create_publisher(Odometry,"/lingao/odom",10)
moving=[False]
def wheels():
    sample=Odometry()
    sample.header.stamp=base.get_clock().now().to_msg()
    sample.header.frame_id="odom"
    sample.child_frame_id="base_foot"
    sample.pose.pose.orientation.w=1.
    sample.twist.twist.linear.x=.1 if moving[0] else 0.
    odom_pub.publish(sample)
base.create_timer(.05,wheels)
mux.create_subscription(Twist,"/cmd_vel",selected.publish,10)

states=[]; velocities=[]; stops=[]
base.create_subscription(Twist,"/cmd_vel_safe",lambda m:velocities.append((time.monotonic(),m.linear.x)),10)
remote.create_subscription(String,"/stop_cmd_vel",lambda m:stops.append((time.monotonic(),m.data)),10)
actor.create_subscription(String,"/fixed/motion_guard",lambda m:states.append(m.data),10)
msg=Twist()
scan=LaserScan()
scan.angle_min=-3.14159265; scan.angle_max=3.14159265; scan.angle_increment=6.2831853/359
scan.range_min=.01; scan.range_max=10.; scan.ranges=[3.]*360
actor.create_timer(.07,lambda:(scans.publish(scan),source.publish(msg)))
spin_thread=threading.Thread(target=spin.spin,daemon=True)
spin_thread.start()
fail=[]
def guard():
    try: actors.run_hardware_guard()
    except BaseException as e: fail.append(repr(e))
guard_thread=threading.Thread(target=guard,daemon=True)

def wait_for(predicate, budget, label):
    start=time.monotonic()
    while not predicate() and time.monotonic()-start<budget and not fail: time.sleep(.025)
    assert predicate(),(label,states[-16:],velocities[-6:],fail)
state=tempfile.TemporaryDirectory()
ledger=ViewLedger(Path(state.name), "fixture-boot")
pin={"class":"physical", "plugin_id":"navigation.pose_motion", "name":"move_to_pose", "version":"1.5.13",
     "resource_id":"rover.base", "provider_id":"navigation.pose_executor", "verifier_id":"navigation.pose_witness",
     "content_digest":"a"*64, "binding":"b"*64}
ledger.install({"pin":pin,"lease_ms":60000,"health_ttl_ms":5000,"min_quiet_ns":1500000000,
                "chassis_profile_sha256":"c"*64},owner_locked=True)
os.environ.update(EDGE_MOTION_LOCK_PORT="8096",EDGE_CALIBRATION_HTTP_BIND="127.0.0.1")
http=_start_lock_http(ledger)
def post(endpoint, **record):
    req=urllib.request.Request("http://127.0.0.1:8096/"+endpoint,data=json.dumps(record).encode())
    try:
        with urllib.request.urlopen(req, timeout=2.) as resp: return resp.status,json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code,json.load(exc)
task="test-rearm"
def attempt(stamp,task_id=task):
    return post("operator-rearm",task_id=task_id,confirmed_at_ns=stamp,operation_id="fixture-explicit-rearm",confirmed=True)
def lock_status():
    with urllib.request.urlopen("http://127.0.0.1:8096/lock-status",timeout=2.) as resp:
        return json.load(resp)
try:
    def hmi_status():
        try:
            with urllib.request.urlopen(os.environ["EDGE_CAL_HMI_STATUS_URL"],timeout=.4) as r: return json.load(r)["takeover"]["estop"]
        except Exception: return None
    wait_for(lambda:hmi_status() is True and len(velocities)>2 and release.get_subscription_count()>=2,9,"candidate startup latch")
    assert not any(v for _,v in velocities)
    code,row=post("operator-lock",task_id=task,operation_id="test-adjust",reason="operator_assist")
    assert code==200,row
    snapshot=lock_status()
    assert snapshot["locked"] and snapshot["task_id"]==task and type(snapshot["unsettled_operations"]) is int
    assert snapshot["unsettled_operations"]==0
    guard_thread.start()
    wait_for(lambda:"estop" in states,3,"guard sees native stop")
    assert attempt(time.time_ns())[0]==422
    confirmed=time.time_ns()
    assert post("operator-zone-clear",task_id=task,confirmed_at_ns=confirmed)[0]==200
    assert attempt(confirmed,"foreign-task")[0]==422
    code,row=attempt(confirmed)
    assert code==409 and "native_hmi_estop" in row["reason"],row
    moving[0]=True
    release.publish(String(data="release"))
    wait_for(lambda:hmi_status() is False,4,"candidate release")
    time.sleep(1.85)
    code,row=attempt(confirmed)
    assert code==409 and "wheels_stationarity_window_missing" in row["reason"],row
    moving[0]=False
    time.sleep(1.85)
    with ledger.write():
        ledger.db.execute("INSERT INTO physical_ops(op,resource,pin,args,state) VALUES('fixture','rover.base','{}','{}','RECOVERY_REQUIRED')")
    assert lock_status()["unsettled_operations"]==1
    code,row=attempt(confirmed)
    assert code==422 and "settlement" in row["error"],row
    with ledger.write():
        ledger.db.execute("UPDATE physical_ops SET settled=1 WHERE op='fixture'")
    assert lock_status()["unsettled_operations"]==0
    code,row=attempt(confirmed)
    assert code==200 and row["rearmed"] and not row["currently_latched"],row
    assert attempt(confirmed)[1]["replayed"]
    print("Lock-owner rearm passed after zone clearance, idle hardware, 1.5s native zeros and wheel standstill",flush=True)
    wait_for(lambda:'ready' in states,10,"native route did not pass signed zero")
    assert velocities and not any(v for _,v in velocities),velocities[-8:]
    print("Native marker and idle readbacks passed",flush=True)
    msg.linear.x=.025
    wait_for(lambda:any(v>0 for _,v in velocities),4,"no authorized synthetic frame")
    start=time.monotonic()
    release.publish(String(data="stop"))
    wait_for(lambda: any(state=="estop" for state in states) and hmi_status() is True,2,"guard did not observe native stop")
    wait_for(lambda:velocities[-1][1]==0,2,"exit not zero")
    time.sleep(.4)
    assert not any(v for t,v in velocities if t>start+.15),velocities[-8:]
    assert attempt(confirmed)[1]["currently_latched"] and Path("/guard-state/software_stop").exists()
    print("Old rearm receipt preserved the later stop; synthetic chassis stayed zero",flush=True)
finally:
    http.shutdown()
    http.server_close()
    ledger.close()
    state.cleanup()
    actors.STOPPING.set()
    if guard_thread.is_alive(): guard_thread.join(2)
    spin.shutdown();spin_thread.join(1);rclpy.shutdown();hmi.terminate();hmi.wait(3)
