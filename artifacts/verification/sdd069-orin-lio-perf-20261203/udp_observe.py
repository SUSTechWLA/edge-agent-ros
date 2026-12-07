"""Read host and already identified MID-360 driver receive counters over a bounded interval."""
import argparse
import json
import os
from pathlib import Path
import time


def counters(path, key):
    lines = path.read_text().splitlines()
    for i, line in enumerate(lines):
        if line.startswith(key + ":"):
            return dict(zip(line.split()[1:], map(int, lines[i+1].split()[1:])))
    return {}


def snapshot(pid, nic):
    p = Path("/proc", str(pid))
    sockets = {}
    for fd in (p/"fd").iterdir():
        try:
            link = os.readlink(fd)
        except FileNotFoundError:
            continue
        if link.startswith("socket:["):
            sockets[link[8:-1]] = {}
    udp = {}
    for family in ("udp", "udp6"):
        for ln in (p/"net"/family).read_text().splitlines()[1:]:
            v = ln.split()
            if v[9] in sockets:
                udp[v[9]] = {"port":int(v[1].split(":")[1],16), "drops":int(v[-1]), "rxq":int(v[4].split(":")[1],16)}
    stats = Path("/sys/class/net",nic,"statistics")
    nic_counters = {k:int((stats/k).read_text()) for k in ("rx_packets","rx_bytes","rx_dropped","rx_errors","rx_missed_errors","rx_fifo_errors","rx_crc_errors")}
    threads = {}
    for q in (p/"task").iterdir():
        try:
            cpu, wait, slices = map(int,(q/"schedstat").read_text().split())
            threads[q.name] = {"name":(q/"comm").read_text().strip(), "run_ns":cpu, "runnable_wait_ns":wait, "timeslices":slices}
        except FileNotFoundError:
            continue
    return {"wall_ns":time.time_ns(),"socket":udp,"nic":nic_counters,"system_udp":counters(p/"net/snmp","Udp"),"threads":threads}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pid",type=int,required=True)
    ap.add_argument("--nic",required=True)
    ap.add_argument("--seconds",type=int,default=30)
    args=ap.parse_args()
    if not 2 <= args.seconds <= 120: raise ValueError("bounded observation required")
    root=Path("/proc",str(args.pid))
    if not (root/"comm").read_text().strip().startswith("livox_ros_drive"):
        raise ValueError("expected Livox ROS driver")
    rows=[snapshot(args.pid,args.nic)]
    for _ in range(args.seconds):
        time.sleep(1)
        rows.append(snapshot(args.pid,args.nic))
    a,b=rows[0],rows[-1]
    delta = lambda old,new: {k:new[k]-old[k] for k in old if k in new}
    result={"pid":args.pid,"uid":root.stat().st_uid,"interface":args.nic,"start_ns":a["wall_ns"],"end_ns":b["wall_ns"],
      "system_udp_first":a["system_udp"], "system_udp_delta":delta(a["system_udp"],b["system_udp"]),
      "link_first":a["nic"], "link_delta":delta(a["nic"],b["nic"]),"sockets":[], "driver_threads":[]}
    for ino, item in a["socket"].items():
        if ino not in b["socket"]: continue
        result["sockets"].append({"local_port":item["port"],"initial_drops":item["drops"],
           "drops_delta":b["socket"][ino]["drops"]-item["drops"],
           "max_sampled_backlog_bytes":max(r["socket"].get(ino,{}).get("rxq",0) for r in rows)})
    for tid,item in a["threads"].items():
        if tid not in b["threads"]: continue
        end=b["threads"][tid]
        result["driver_threads"].append({"tid":int(tid),"name":item["name"],
           "cpu_ms":(end["run_ns"]-item["run_ns"])/1e6, "runnable_wait_ms":(end["runnable_wait_ns"]-item["runnable_wait_ns"])/1e6,
           "timeslices":end["timeslices"]-item["timeslices"]})
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__ == "__main__": main()
