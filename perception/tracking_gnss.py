"""Vehicle-pose and GNSS provenance for the explicit site tracking manifest, v1.0.1."""
from collections import deque
from dataclasses import replace
import json
import math
import re

from ros_adapter.slam_adapter import load_slam_manifest
from edge_contracts.gnss_enu import lla_to_enu


def gga_stamp(raw, now_ns):
    text = raw.strip()
    sentence = text if text.startswith("$") else json.loads(text)["gngga"]
    utc = re.fullmatch(r"(\d{2})(\d{2})(\d{2})(?:\.(\d{1,9}))?", sentence.split(",")[1])
    if not utc:
        raise ValueError("missing_gga_utc")
    hour, minute, second = map(int, utc.groups()[:3])
    if hour >= 24 or minute >= 60 or second >= 60:
        raise ValueError("invalid_gga_utc")
    day = 86400 * 10**9
    stamp = now_ns // day * day + (hour * 3600 + minute * 60 + second) * 10**9
    stamp += int((utc[4] or "").ljust(9, "0"))
    return min((stamp-day, stamp, stamp+day), key=lambda candidate: abs(candidate-now_ns))


class VehicleTracking:
    def __init__(self, path):
        manifest = self.manifest = load_slam_manifest(path)
        self.node = manifest.get("vehicle_pose_publisher")
        if not isinstance(self.node, str) or not re.fullmatch(r"/[a-zA-Z0-9_]+(?:/[a-zA-Z0-9_]+)*", self.node):
            raise ValueError("explicit_vehicle_pose_publisher_required")
        self.frames = manifest["frames"]
        self.topic = manifest["ros_endpoints"]["odometry"]
        self.status_topic=manifest["ros_endpoints"]["odometry_status"]
        self.gnss_publishers=manifest.get("gnss_publishers",{})
        if not isinstance(self.gnss_publishers,dict) or not all(isinstance(k,str) and isinstance(v,str) and
                re.fullmatch(r"/[A-Za-z0-9_/]+",k) and re.fullmatch(r"/[A-Za-z0-9_/]+",v)
                for k,v in self.gnss_publishers.items()):
            raise ValueError("invalid_gnss_publisher_bindings")
        self.age_ns = manifest["watchdog"]["odometry_timeout_ms"]*10**6
        self.poses = deque(maxlen=64)
        self.gid = self.fault = self.gnss_source = self.antenna_revision = None
        self.antenna_fault = None
        self.pose_source_present = False
        self.fix_stamp = 0
        self.fix_gids = {}
        self.last_eligible_gga_ns = 0
        self.received = {}
        self.epoch=self.boot_id=self.status_gid=None
        self.health_stamp=self.last_constraint=0
        self.health_arrival=0.
        self.health_ready=False
        self.reacquiring=False
        self.recovery_points=deque(maxlen=64)

    def bind_antenna(self, record, aligner):
        """Track the active registry's calibrated horizontal lever arm independently of local pose."""
        extrinsic = (record or {}).get("gnss_extrinsics") or {}
        lever = extrinsic.get("lever_arm_m")
        if self.antenna_fault == "antenna_registration_changed":
            return
        if not lever or extrinsic.get("parent_frame") != self.frames["base_frame"]:
            if self.antenna_revision:
                self.antenna_fault = "antenna_registration_missing"
            return
        if aligner.lever_arm_xy is not None and tuple(lever[:2]) != aligner.lever_arm_xy:
            self.antenna_fault = "antenna_registration_changed"
            return
        aligner.set_lever_arm(*lever[:2])
        self.antenna_revision = record["calibration_revision"]
        self.antenna_fault = None

    def health(self,data,gid,mono):
        if not gid:
            self.health_ready=False
            return
        if self.status_gid and self.status_gid!=gid:
            self.fault="tracking_status_source_changed"
            return
        epoch,boot=data.get("epoch"),data.get("boot_id")
        if data.get("output_topic")!=self.topic or not all(isinstance(v,str) and v for v in (epoch,boot)):
            self.health_ready=False
            return
        stamp=(data.get("last_stamp_ns") or {}).get("lio")
        if self.epoch is not None and (epoch,boot)!=(self.epoch,self.boot_id):
            self.fault="tracking_epoch_changed"
            return
        self.epoch,self.boot_id,self.status_gid=epoch,boot,gid
        self.health_ready=data.get("state")=="READY" and type(stamp) is int
        self.health_stamp=stamp if type(stamp) is int else 0
        self.health_arrival=mono

    def odometry(self, *, gid, frame, child, stamp, now, mono, x, y, yaw):
        if self.fault:
            return False
        self.pose_source_present=bool(gid)
        if not gid:
            return False
        if (self.gid and self.gid != gid or
                (frame,child) != (self.frames["odom_frame"], self.frames["base_frame"])):
            self.fault = "tracking_source_changed"
            return False
        if self.poses and stamp < self.poses[-1][0]:
            self.fault = "tracking_clock_reversed"
            return False
        if (stamp <= 0 or not -50_000_000 <= now-stamp <= self.age_ns or
                self.poses and stamp == self.poses[-1][0] or not all(map(math.isfinite,(x,y,yaw)))):
            return False
        self.gid = gid
        self.poses.append((stamp,mono,dict(x=x,y=y,yaw=yaw)))
        return True

    def latest(self, now, mono):
        if (self.poses and self.pose_source_present and not self.fault and self.health_ready and mono-self.health_arrival <= .6 and
                -50_000_000<=now-self.health_stamp<=self.age_ns):
            stamp, arrival, pose = self.poses[-1]
            if -50_000_000 <= now-stamp <= self.age_ns and (mono-arrival)*1e9 <= self.age_ns:
                return pose
        return None

    def recovery_witnessed(self,engine,obs,pose,stamp,kind):
        east,north,_=lla_to_enu(obs.latitude,obs.longitude,obs.altitude,engine.origin_lla)
        lx,ly=engine.lever_arm_xy
        c,s=math.cos(pose["yaw"]),math.sin(pose["yaw"])
        ax,ay=pose["x"]+c*lx-s*ly,pose["y"]+s*lx+c*ly
        pe,pn=engine.t_map_odom.apply_point((ax,ay))
        limit=max(.35,3*obs.pos_std_m)
        if math.hypot(pe-east,pn-north)>limit+min(1.5,3*engine.pos_std_m):
            self.recovery_points.clear()
            return False
        if self.recovery_points:
            prev=self.recovery_points[-1]
            if kind!=prev[1] or stamp-prev[0]>2_500_000_000 or math.hypot(
                    (pe-prev[2])-(east-prev[4]),(pn-prev[3])-(north-prev[5]))>limit:
                self.recovery_points.clear()
        self.recovery_points.append((stamp,kind,pe,pn,east,north))
        first=self.recovery_points[0]
        return (len(self.recovery_points)>=3 and stamp-first[0]>=400_000_000 and
                math.hypot(pe-first[2],pn-first[3])>=engine.min_span_m and
                math.hypot(east-first[4],north-first[5])>=engine.min_span_m)

    def observation(self, aligner, obs, *, kind, gid, stamp, now, mono):
        if (self.antenna_fault or not gid or self.fix_gids.get(kind,gid) != gid or not self.latest(now,mono)
                or stamp <= self.fix_stamp or not -50_000_000 <= now-stamp <= 1_500_000_000):
            return False
        if kind == "NavSatFix" and now - self.last_eligible_gga_ns <= 800_000_000:
            return False
        paired = min(self.poses, key=lambda p: abs(p[0]-stamp))
        if abs(paired[0]-stamp) > self.age_ns:
            return False
        self.fix_gids[kind]=gid
        if (not obs.admitted_coarse and self.gnss_source and self.gnss_source!=kind and
                aligner.last_fix and aligner.last_fix.admitted_coarse and now-self.fix_stamp<=800_000_000):
            return False
        if kind == "GGA" and obs.admitted_coarse:
            self.last_eligible_gga_ns = now
        # The site uses a single antenna. A course/heading in a GGA wrapper is not a measured base yaw.
        obs = replace(obs,heading_rad=None,heading_std_rad=None)
        pose = paired[2]
        self.gnss_source,self.fix_stamp = kind,stamp
        if aligner.aligned and self.last_constraint and now-self.last_constraint>2_500_000_000:
            self.reacquiring=True
        if self.reacquiring:
            aligner.last_fix=obs
            if not obs.admitted_coarse:
                self.recovery_points.clear()
                return True
            if not self.recovery_witnessed(aligner,obs,pose,stamp,kind):
                return True
        old_updates=aligner.updates_applied
        was_aligned=aligner.aligned
        aligner.observe_rtk(obs,odom_x=pose["x"],odom_y=pose["y"],odom_yaw=pose["yaw"],odometry_already_predicted=True)
        if aligner.aligned and (not was_aligned or aligner.updates_applied>old_updates):
            self.last_constraint=stamp
            self.reacquiring=False
            self.recovery_points.clear()
        return True

    def annotate(self, data, aligner, pose, now):
        fresh = bool(self.fix_stamp and -50_000_000 <= now-self.fix_stamp <= 2_500_000_000)
        valid = bool(fresh and aligner.last_fix and aligner.last_fix.admitted_coarse)
        data.update(tracking_frame=self.frames["odom_frame"],robot_base_frame=self.frames["base_frame"],
                    global_frame=self.frames["global_frame"],tracking_pose=pose,tracking_topic=self.topic,
                    tracking_provider_version="1.0.1",tracking_manifest_sha256=self.manifest["manifest_sha256"],tracking_source_gid=self.gid,
                    tracking_stamp_ns=str(self.poses[-1][0]) if self.poses else None,tracking_fault=self.fault,
                    gnss_origin_lla=aligner.origin_lla,gnss_source=self.gnss_source,
                    odom_epoch=self.epoch,odom_boot_id=self.boot_id,enu_origin=aligner.origin_lla,alignment_map_ref=None,
                    antenna_calibration_revision=self.antenna_revision,antenna_fault=self.antenna_fault,
                    gnss_fix_fresh=fresh,gnss_fix_usable=valid and not self.antenna_fault,
                    gnss_fix_stamp_ns=str(self.fix_stamp) if self.fix_stamp else None)
        if self.received:
            latest=max(self.received.values(),key=lambda r:r["arrival_ns"])
            age=now-latest["arrival_ns"]
            data["gnss_receiver"]={**latest,"arrival_ns":str(latest["arrival_ns"]),
                                  "state":"STALE" if age>2_500_000_000 else
                                  "NO_FIX" if latest["quality"]==0 else
                                  "UNCOMMISSIONED" if not latest["source_registered"] else
                                  "OBSERVED" if latest["quality"] is not None else "UNREADABLE"}
        else:
            data["gnss_receiver"]={"state":"OFFLINE","source_registered":False}
        if not aligner.aligned or pose is None:
            data["map_pose"] = None
        if not aligner.aligned:
            data.update(t_map_odom=None,drift_correction_m=None,drift_yaw_deg=None)
        if not pose:
            data.update(mode="TRACKING_UNAVAILABLE", aligned=False)
        elif self.antenna_fault:
            data["mode"]="GNSS_ANTENNA_UNREGISTERED"
        elif not valid and aligner.aligned and self.last_constraint and now-self.last_constraint<=2_500_000_000:
            data["mode"]="GNSS_HOLD_PENDING"
        elif not valid:
            data["mode"]="INDOOR_ODOM_HOLD"
        elif aligner.lever_arm_xy is None:
            data["mode"]="GNSS_ANTENNA_UNREGISTERED"
        elif self.reacquiring:
            data["mode"]="GNSS_REACQUIRING"
        data["gnss_constraint_live"]=bool(pose and valid and not self.antenna_fault and self.last_constraint and
                                          now-self.last_constraint<=2_500_000_000 and not self.reacquiring)
        if self.gnss_source == "NavSatFix":
            data["rtk"].update(satellites=None,hdop=None)
        if aligner.last_fix is None:
            data["rtk"].update(fix_quality=None, satellites=None, hdop=None)
        if not fresh:
            data["rtk"].update(admitted_tight=False,admitted_coarse=False)
