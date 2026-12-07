"""Receive front MID-360 only. Compare two concurrent probes with identical measurement windows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import time

import numpy as np
import rclpy
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import PointCloud2, Imu


def own_udp():
    ports = {v[9]: (int(v[1].split(":")[1],16),int(v[-1])) for v in
             (ln.split() for ln in Path("/proc/self/net/udp").read_text().splitlines()[1:])}
    result = {}
    for fd in Path("/proc/self/fd").iterdir():
        try:
            link = os.readlink(fd)
            if not link.startswith("socket:[") or link[8:-1] not in ports: continue
            port,drops = ports[link[8:-1]]
            with socket.fromfd(int(fd.name),socket.AF_INET,socket.SOCK_DGRAM) as s:
                result[link[8:-1]]={"port":port,"drops":drops,"rcvbuf":s.getsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF)}
        except FileNotFoundError: continue
    return result


def moments(values):
    if not len(values): return {}
    return {k:float(v) for k,v in zip(("p50","p95","p99","max"),np.percentile(values,[50,95,99,100]))}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--label",choices=("small","large"),required=True)
    p.add_argument("--start",type=int,required=True)
    p.add_argument("--seconds",type=int,default=40)
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    if not 5 <= args.seconds <= 120:raise ValueError("bounded duration required")
    rclpy.init()
    node=rclpy.create_node("edge_dds_receive_"+args.label,enable_rosout=False,start_parameter_services=False)
    queues={}; counts={}; pubs={}
    imu="/livox/imu_192_168_123_210"; lidar="/livox/lidar_192_168_123_210"
    def callback(key):
        def on_msg(msg):
            wall=time.time_ns()
            if not args.start * 10**9 <= wall < (args.start+args.seconds)*10**9: return
            h=msg.header.stamp
            queues[key].append((h.sec*10**9+h.nanosec,time.monotonic_ns(),wall))
        return on_msg
    for key,typ,topic,depth,reliability in (
        ("lidar_best200",PointCloud2,lidar,200,ReliabilityPolicy.BEST_EFFORT),
        ("imu_best4000",Imu,imu,4000,ReliabilityPolicy.BEST_EFFORT),
        ("imu_best5",Imu,imu,5,ReliabilityPolicy.BEST_EFFORT),
        ("imu_reliable4000",Imu,imu,4000,ReliabilityPolicy.RELIABLE)):
        queues[key]=[]
        node.create_subscription(typ,topic,callback(key),QoSProfile(depth=depth,reliability=reliability))
    while time.time() < args.start:rclpy.spin_once(node,timeout_sec=.03)
    start=own_udp()
    while time.time() < args.start+args.seconds:rclpy.spin_once(node,timeout_sec=.03)
    stop=own_udp()
    for t in (imu,lidar):
        pubs[t]=[{"name":ep.node_name,"reliability":ep.qos_profile.reliability.name} for ep in node.get_publishers_info_by_topic(t)]
    report={"label":args.label,"start_s":args.start,"seconds":args.seconds,"uid":os.getuid(),"publishers":pubs,
        "sockets":[{"port":v["port"],"rcvbuf":v["rcvbuf"],"drops_delta":stop[k]["drops"]-v["drops"]} for k,v in start.items() if k in stop],"subscriptions":{}}
    for key,rows in queues.items():
        if len(rows)<10:raise RuntimeError("too few frames on "+key)
        a=np.array(rows,dtype=np.int64)
        report["subscriptions"][key]={"received":len(a),"source_gap_ms":moments(np.diff(a[:,0])/1e6),"callback_gap_ms":moments(np.diff(a[:,1])/1e6),
            "source_age_ms":moments((a[:,2]-a[:,0])/1e6),"unique_stamps":len(set(a[:,0])),
            "source_stamp_sha256":hashlib.sha256(a[:,0].astype("<i8").tobytes()).hexdigest()}
    args.output.write_text(json.dumps(report,indent=2)+"\n")
    node.destroy_node();rclpy.shutdown()


if __name__=="__main__":main()
