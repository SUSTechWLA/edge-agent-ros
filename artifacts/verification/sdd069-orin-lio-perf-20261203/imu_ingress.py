"""Passively sample MID-360 IMU packet times through libpcap. Store aggregate timings only."""
import argparse
from collections import Counter, defaultdict
import ctypes as c
from ctypes.util import find_library
import json
import socket
import struct
import time

import numpy as np


class Bpf(c.Structure):
    _fields_ = [("length",c.c_uint),("instructions",c.c_void_p)]


class Header(c.Structure):
    _fields_ = [("seconds",c.c_long),("microseconds",c.c_long),
                ("captured",c.c_uint),("wire_length",c.c_uint)]


def summary(values):
    return {k:float(v) for k,v in zip(("median","p95","p99","max"),np.percentile(values,[50,95,99,100]))}


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--nic",required=True)
    ap.add_argument("--front",required=True)
    ap.add_argument("--rear",required=True)
    ap.add_argument("--seconds",type=int,default=30)
    args=ap.parse_args()
    front,rear=(socket.inet_ntoa(socket.inet_aton(x)) for x in (args.front,args.rear))
    if not 2 <=args.seconds <= 120: raise ValueError("bounded observation required")
    lib=c.CDLL(find_library("pcap") or "libpcap.so.0.8")
    lib.pcap_open_live.argtypes=[c.c_char_p,c.c_int,c.c_int,c.c_int,c.c_char_p]
    lib.pcap_open_live.restype=c.c_void_p
    lib.pcap_compile.argtypes=[c.c_void_p,c.POINTER(Bpf),c.c_char_p,c.c_int,c.c_uint]
    lib.pcap_setfilter.argtypes=[c.c_void_p,c.POINTER(Bpf)]
    lib.pcap_freecode.argtypes=[c.POINTER(Bpf)]
    lib.pcap_datalink.argtypes=[c.c_void_p]
    lib.pcap_next_ex.argtypes=[c.c_void_p,c.POINTER(c.POINTER(Header)),c.POINTER(c.POINTER(c.c_ubyte))]
    lib.pcap_stats.argtypes=[c.c_void_p,c.c_void_p]
    lib.pcap_close.argtypes=[c.c_void_p]
    error=c.create_string_buffer(256)
    handle=lib.pcap_open_live(args.nic.encode(),88,0,100,error)
    if not handle: raise RuntimeError(error.value)
    rows=defaultdict(list)
    try:
        if lib.pcap_datalink(handle)!=1: raise ValueError("requires Ethernet link-layer headers")
        bpf=Bpf()
        rule=f"ip and udp dst port 56401 and (src host {front} or src host {rear})".encode()
        if lib.pcap_compile(handle,c.byref(bpf),rule,1,0xffffffff): raise ValueError("invalid capture filter")
        if lib.pcap_setfilter(handle,c.byref(bpf)): raise RuntimeError("failed to attach capture filter")
        lib.pcap_freecode(c.byref(bpf))
        end=time.monotonic()+args.seconds
        header=c.POINTER(Header)(); data=c.POINTER(c.c_ubyte)()
        started=time.time_ns()
        while time.monotonic()<end:
            status=lib.pcap_next_ex(handle,c.byref(header),c.byref(data))
            if status==0: continue
            if status!=1: raise RuntimeError(f"pcap read error {status}")
            h=header.contents; packet=c.string_at(data,h.captured)
            if packet[12:14]!=b"\x08\x00": continue
            offset=14+(packet[14]&15)*4+8
            if len(packet)<offset+36 or packet[offset+10]!=0: continue
            src=socket.inet_ntoa(packet[26:30])
            rows[src].append((h.seconds*10**9+h.microseconds*1000,struct.unpack_from("<Q",packet,offset+28)[0],packet[offset+11]))
        stats=(c.c_uint*8)()
        if lib.pcap_stats(handle,c.byref(stats)): raise RuntimeError("pcap statistics unavailable")
        out={"start_ns":started,"end_ns":time.time_ns(),"interface":args.nic,"kernel_capture_drops":int(stats[1]),"nic_capture_drops":int(stats[2]),"imus":{}}
        for name,ip in (("front",front),("rear",rear)):
            values=rows[ip]
            if len(values)<10: raise RuntimeError("insufficient on-wire IMU frames")
            a=np.array(values,dtype=np.int64)
            out["imus"][name]={"frames":len(a),"time_type":dict(Counter(int(v) for v in a[:,2])),
                "wire_kernel_arrival_gap_ms":summary(np.diff(a[:,0])/1e6),"on_wire_device_stamp_gap_ms":summary(np.diff(a[:,1])/1e6)}
        print(json.dumps(out,indent=2))
    finally: lib.pcap_close(handle)


if __name__ == "__main__": main()
