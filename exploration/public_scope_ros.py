"""Read registered site inputs and publish grounded semantic observations; no actuator interfaces."""
from collections import deque
from hashlib import sha256
import json
import math
from pathlib import Path
from threading import RLock
import time
from xml.etree import ElementTree as ET

import cv2
import numpy as np
from exploration.public_scope import Capture, NS, digest, transform
from perception.rgbd.pairs import Synchronizer, stamp


def registration(receipt_file,urdf_file,urdf_hash):
    raw,xml = Path(receipt_file).read_bytes(),Path(urdf_file).read_bytes()
    if sha256(xml).hexdigest() != urdf_hash:
        raise ValueError("robot_mount_identity_mismatch")
    receipt = json.loads(raw)
    if receipt.get("verified") is not True or receipt.get("outcome") != "validation_passed":
        raise ValueError("verified_camera_lidar_receipt_required")
    sensor = receipt["sensors"]
    camera,lidar = sensor["camera"]["frame"],sensor["lidars"]["front"]["frame"]
    extrinsic = receipt["transforms"]["front"]
    if extrinsic["child_frame"] != lidar or extrinsic["parent_frame"] != camera or extrinsic["validation"]["count"] < 2:
        raise ValueError("camera_lidar_chain_mismatch")
    joints = [j for j in ET.fromstring(xml).findall("joint") if j.get("type") == "fixed"
              and j.find("parent").get("link") == "base_foot" and j.find("child").get("link") == lidar]
    if len(joints) != 1:
        raise ValueError("base_lidar_joint_unavailable")
    origin = joints[0].find("origin")
    xyz = list(map(float,origin.get("xyz").split()))
    r,p,y = (v/2 for v in map(float,origin.get("rpy").split()))
    cr,cp,cy = map(math.cos,(r,p,y))
    sr,sp,sy = map(math.sin,(r,p,y))
    q = [sr*cp*cy-cr*sp*sy,cr*sp*cy+sr*cp*sy,cr*cp*sy-sr*sp*cy,cr*cp*cy+sr*sp*sy]
    base_cam = transform(xyz,q) @ np.linalg.inv(transform(extrinsic["translation_m"],extrinsic["rotation_xyzw"]))
    calibration_id = receipt.get("calibration_id") or receipt.get("calibration_revision") or receipt["revision"]
    return dict(robot_id=sensor["robot_id"],calibration_id=calibration_id,camera=camera,
                receipt_sha256=sha256(raw).hexdigest(),urdf_sha256=urdf_hash,base_cam=base_cam)


def pose_data(msg):
    p,q = msg.pose.pose.position,msg.pose.pose.orientation
    value = transform([p.x,p.y,p.z],[q.x,q.y,q.z,q.w])
    return value,[p.x,p.y,math.atan2(value[1,0],value[0,0])]


def image_signature(color):
    if color.encoding.lower() not in ("rgb8","bgr8"):
        raise ValueError("color_image_required")
    pixels = np.ndarray((color.height,color.width,3),np.uint8,buffer=memoryview(color.data),strides=(color.step,3,1))
    grey = cv2.resize(pixels,(12,8),interpolation=cv2.INTER_AREA).mean(axis=2)
    return tuple(int(v) for v in grey.ravel())


def measured_capture(pair,meta,pose_matrix,pose,reg,scan,signature):
    color,depth,info = pair.messages
    if (color.header.frame_id != reg["camera"] or color.encoding.lower() not in ("bgr8","rgb8") or
            info.distortion_model not in ("plumb_bob","rational_polynomial","") or
            len(info.d) not in (0,4,5,8,12,14) or not np.isfinite(info.d).all()):
        raise ValueError("camera_geometry_unavailable")
    k,d = np.array(info.k,dtype=float).reshape(3,3),np.array(info.d,dtype=float)
    if abs(k[0,1])+abs(k[1,0])+abs(k[2,0])+abs(k[2,1]) > 1e-5:
        raise ValueError("camera_geometry_unavailable")
    h,w = color.height,color.width
    pixels = np.ndarray((h,w,3),np.uint8,buffer=memoryview(color.data),strides=(color.step,3,1))
    if color.encoding.lower() == "rgb8":
        pixels = cv2.cvtColor(pixels,cv2.COLOR_RGB2BGR)
    factor = min(1.,800/w,600/h)
    small = cv2.resize(pixels,(max(1,round(w*factor)),max(1,round(h*factor))),interpolation=cv2.INTER_AREA)
    ok,jpeg = cv2.imencode(".jpg",small,[cv2.IMWRITE_JPEG_QUALITY,78])
    if not ok or len(jpeg) > 192*1024:
        raise ValueError("thumbnail_unavailable")
    dt = np.dtype((">" if depth.is_bigendian else "<")+("u2" if depth.encoding.upper()=="16UC1" else "f4"))
    z = np.ndarray((h,w),dt,buffer=memoryview(depth.data),strides=(depth.step,dt.itemsize)).astype(np.float32)
    if dt.kind == "u":
        z *= .001
    image = jpeg.tobytes()
    meta = dict(meta,stamps_ns=list(map(stamp,pair.messages)),pair_id=pair.id,camera_frame=reg["camera"],
                receipt_sha256=reg["receipt_sha256"],urdf_sha256=reg["urdf_sha256"],image_sha256=sha256(image).hexdigest(),
                depth_sha256=sha256(memoryview(depth.data)).hexdigest(),dimensions=[w,h],k=k.tolist(),d=d.tolist(),
                capture_pose=pose_matrix.tolist(),base_from_camera=reg["base_cam"].tolist(),ground_z=float(pose_matrix[2,3]))
    return Capture(stamp(color),pose,pose_matrix @ reg["base_cam"],k,d,z,image,meta,scan,signature)


class Observer:
    def __init__(self,node,options,reg):
        from nav_msgs.msg import OccupancyGrid,Odometry
        from rclpy.qos import DurabilityPolicy,QoSProfile,qos_profile_sensor_data
        from sensor_msgs.msg import CameraInfo,Image,LaserScan
        from std_msgs.msg import String
        self.node,self.reg,self.options = node,reg,options
        self.sync = Synchronizer(str(time.time_ns()))
        self.streams = {
            "color":(options.color,Image,options.camera_owner), "depth":(options.depth,Image,options.camera_owner),
            "info":(options.info,CameraInfo,options.camera_owner),"pose":(options.pose,Odometry,options.perception_owner),
            "grid":(options.map,OccupancyGrid,options.perception_owner),"wheel":(options.wheel,Odometry,options.wheel_owner),
            "scan":(options.scan,LaserScan,options.scan_owner or options.perception_owner)}
        self.history = {k:deque(maxlen=96) for k in ("pose","wheel","grid")}
        self.gids,self.graph,self.scan,self.lock = {},None,None,RLock()
        self.publisher = node.create_publisher(String,options.semantic,10)
        for k,(topic,typ,_) in self.streams.items():
            qos = QoSProfile(depth=1,durability=DurabilityPolicy.TRANSIENT_LOCAL) if k == "grid" else qos_profile_sensor_data
            node.create_subscription(typ,topic,self.callback(k),qos)
        node.create_timer(.35,self.refresh_sources)

    def clear_samples(self):
        self.sync.clear("waiting","publisher_changed")
        self.sync.last.clear()
        for rows in self.history.values():
            rows.clear()
        self.scan = None

    def refresh_sources(self):
        with self.lock:
            try:
                graph = self.sources()
            except ValueError:
                graph = None
            if graph != self.graph:
                self.clear_samples()
                self.graph = graph

    def callback(self,key):
        def receive(msg,info=None):
            now = self.node.get_clock().now().nanoseconds
            stamp_ns = stamp(msg)
            raw = info.get("publisher_gid") if isinstance(info,dict) else getattr(info,"publisher_gid",None)
            gid = bytes(raw).hex() if raw is not None and any(raw) else None
            with self.lock:
                if gid and self.gids.get(key) and self.gids[key] != gid:
                    self.clear_samples()
                    self.graph = None
                self.gids[key] = gid
                if key in ("color","depth","info"):
                    self.sync.accept(key,msg,time.monotonic(),now)
                elif key == "scan":
                    self.scan = msg
                elif key == "grid":
                    epoch = msg.info.map_load_time
                    self.history[key].append((stamp_ns,(msg.header.frame_id,epoch.sec*NS+epoch.nanosec),gid))
                else:
                    self.history[key].append((stamp_ns,msg,gid))
        return receive

    def sources(self):
        result = {}
        for key,(topic,_,owner) in self.streams.items():
            endpoints = self.node.get_publishers_info_by_topic(topic)
            if len(endpoints) != 1:
                raise ValueError("unique_"+key+"_publisher_required")
            endpoint = endpoints[0]
            node = endpoint.node_namespace.rstrip("/")+"/"+endpoint.node_name
            raw = bytes(endpoint.endpoint_gid)
            if node != owner or not any(raw) or self.gids.get(key) not in (None,raw.hex()):
                raise ValueError(key+"_publisher_mismatch")
            result[key] = raw.hex()
        return result

    def snapshot(self,request):
        now = self.node.get_clock().now().nanoseconds
        with self.lock:
            gids = self.sources()
            if gids != self.graph:
                self.clear_samples()
                self.graph = gids
                raise ValueError("visual_observation_pending")
            if (request["robot_id"] != self.reg["robot_id"] or request["calibration_id"] != self.reg["calibration_id"]
                    or request["frame"] != self.options.frame or gids["grid"] != request["map_source"]
                    or gids["pose"] != request["pose_source"]):
                raise ValueError("scene_identity_changed")
            for key,t in (("grid",request["grid_stamp_ns"]),("pose",request["pose_stamp_ns"])):
                records = self.history[key]
                if not records or not 0 <= now-t <= 1.3*NS:
                    raise ValueError("scene_samples_stale")
                s,value,gid = min(records,key=lambda v:abs(v[0]-t))
                if abs(s-t) > .12*NS or gid not in (None,gids[key]) or s < request["epoch_ns"]:
                    raise ValueError("scene_sample_unmatched")
                if key == "grid" and value != (request["frame"],request["epoch_ns"]):
                    raise ValueError("map_epoch_changed")
                if key == "pose" and (value.header.frame_id != request["frame"] or value.child_frame_id != "base_foot"
                        or math.dist(pose_data(value)[1][:2],request["pose_xy"]) > .06):
                    raise ValueError("requested_pose_changed")
            self.sync.refresh(time.monotonic(),now)
            code,pair = self.sync.find(None)
            if code != 200 or not self.scan:
                raise ValueError("registered_rgbd_or_scan_unavailable")
            frame_ns = stamp(pair.messages[0])
            if not request["epoch_ns"] <= frame_ns <= now or now-frame_ns > .65*NS:
                raise ValueError("registered_capture_stale")
            wheel = [r for r in self.history["wheel"] if frame_ns-.8*NS <= r[0] <= now]
            if (len(wheel) < 4 or wheel[0][0] > frame_ns-.45*NS or now-wheel[-1][0] > .18*NS
                    or any(not 0 < b[0]-a[0] < .18*NS for a,b in zip(wheel,wheel[1:]))):
                raise ValueError("fresh_standstill_required")
            for _,msg,gid in wheel:
                twist = msg.twist.twist
                speeds = [np.linalg.norm([v.x,v.y,v.z]) for v in (twist.linear,twist.angular)]
                if gid not in (None,gids["wheel"]) or not (speeds[0] < .005 and speeds[1] < .02):
                    raise ValueError("fresh_standstill_required")
            t,msg,gid = min(self.history["pose"],key=lambda row:abs(row[0]-frame_ns))
            if (abs(t-frame_ns) > .09*NS or msg.header.frame_id != request["frame"] or msg.child_frame_id != "base_foot"
                    or gid not in (None,gids["pose"])):
                raise ValueError("capture_pose_unmatched")
            matrix,pose = pose_data(msg)
            scan = self.scan
            if (abs(stamp(scan)-frame_ns) > .23*NS or scan.header.frame_id != self.options.scan_frame
                    or not math.isfinite(scan.angle_increment) or scan.angle_increment <= 0 or not scan.ranges):
                raise ValueError("capture_scan_unmatched")
            if math.dist(pose[:2],request["pose_xy"]) > .06:
                raise ValueError("capture_no_longer_stationary")
            meta = dict(frame=request["frame"],epoch_ns=request["epoch_ns"],sources=gids,pose_stamp_ns=t,
                        scan_stamp_ns=stamp(scan),wheel_stamps_ns=[wheel[0][0],wheel[-1][0]],
                        robot_id=self.reg["robot_id"],calibration_id=self.reg["calibration_id"])
            meta.update(scan_frame=scan.header.frame_id,scan_origin_x_m=self.options.scan_origin_x)
            freeze_scan = (scan.angle_min,scan.angle_increment,tuple(scan.ranges),self.options.scan_origin_x)
            signature = image_signature(pair.messages[0])
            return dict(gids=gids,pose=pose,stamp=frame_ns,now=now,signature=signature,
                        capture=lambda:measured_capture(pair,meta,matrix,pose,self.reg,freeze_scan,signature))

    def publish(self,row):
        from std_msgs.msg import String
        self.publisher.publish(String(data=json.dumps(row,allow_nan=False,ensure_ascii=False,separators=(",",":"))))
