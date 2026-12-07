"""Read-only FAST-LIVO2 IMU odometry to a stationary-anchored vehicle frame, v1.0.2."""
import argparse
from collections import deque
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

import numpy as np

from edge_contracts.spatial_facts import rotation


def vector(values, size):
    value = np.asarray(values, dtype=float)
    if value.shape != (size,) or not np.isfinite(value).all():
        raise ValueError("invalid_vector")
    return value


def quaternion(values):
    value = vector(values, 4)
    norm = np.linalg.norm(value)
    if abs(norm - 1) > .01:
        raise ValueError("invalid_quaternion")
    return value / norm


def product(left, right):
    a, b = left[:3], right[:3]
    return np.r_[left[3]*b + right[3]*a + np.cross(a, b), left[3]*right[3] - np.dot(a, b)]


def matrix(q):
    return np.array(rotation([0., 0., 0.], q))[:, :3]


def inverse(q):
    return q * [-1, -1, -1, 1]


def skew(v):
    x, y, z = v
    return np.array([[0., -z, y], [z, 0., -x], [-y, x, 0.]])


def separation(first, second):
    dot = min(1., abs(np.dot(first[1], second[1])))
    return np.linalg.norm(first[0] - second[0]), 2 * math.acos(dot)


def covariance(raw, axis, translation_jacobian):
    cov = vector(raw, 36).reshape(6, 6)
    jacobian = np.block([[axis, translation_jacobian], [np.zeros((3, 3)), axis]])
    return (jacobian @ cov @ jacobian.T).ravel().tolist()


DEFAULTS = {"stationary_s":2., "max_gap_s":.4, "max_age_s":.4, "future_tolerance_s":.05,
            "stationary_linear_mps":.025, "stationary_angular_radps":.035,
            "stationary_drift_m":.035, "stationary_rotation_rad":.035,
            "max_translation_jump_m":.28, "max_rotation_jump_rad":.35}

# These bounds are independent of the downstream consumer's motion and freshness gates.
HARD_GAP_S = 1.
RECOVERY_WINDOW_S = .5
RECOVERY_MIN_FRAMES = 5
DISPUTED_TWIST_WINDOW_S = 2.
DISPUTED_TWIST_MIN_FRAMES = 10


class PoseAdapter:
    def __init__(self, config, digest):
        if config.get("schema_version") != 1:
            raise ValueError("invalid_schema")
        self.config, self.digest = config, digest
        for name in ("boot_id", "epoch", "input_frame", "input_child", "wheel_frame", "wheel_child",
                     "output_frame", "output_child"):
            if not isinstance(config.get(name), str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.:/-]{0,126}", config[name]):
                raise ValueError(f"invalid_{name}")
        for name in ("input_node", "wheel_node"):
            if not isinstance(config.get(name), str) or not re.fullmatch(r"/[A-Za-z0-9_/]+", config[name]):
                raise ValueError(f"invalid_{name}")
        topics = [config.get(key) for key in ("input_topic", "wheel_topic", "output_topic", "status_topic")]
        if any(not isinstance(t, str) or not re.fullmatch(r"/[A-Za-z0-9_/]+", t) for t in topics) or len(set(topics)) != 4:
            raise ValueError("invalid_or_overlapping_topics")
        ext = config["T_base_imu"]
        if (not isinstance(ext.get("source"), str) or not ext["source"].strip() or
                not re.fullmatch(r"[0-9a-f]{64}", ext.get("source_sha256", ""))):
            raise ValueError("missing_installation_source")
        self.offset = vector(ext["translation_m"], 3)
        self.mount_q = quaternion(ext["quaternion_xyzw"])
        self.mount = matrix(self.mount_q)
        overrides = config.get("limits", {})
        if not isinstance(overrides, dict) or set(overrides) - DEFAULTS.keys():
            raise ValueError("unknown_limit")
        self.limits = {**DEFAULTS, **overrides}
        if any(type(v) not in (int, float) or not 0 < v < math.inf for v in self.limits.values()) or self.limits["stationary_s"] < 2:
            raise ValueError("invalid_limits")
        self.first, self.previous, self.gids = {}, {}, {}
        self.origin = self.fault = self.anchor_stamp_ns = None
        self.reason = "waiting_for_sources"
        self.wheel_history = deque(maxlen=2048)
        self.recovery = self.last_recovery = None
        self.recovery_evidence = None
        self.fault_evidence = None
        self.recoveries = 0

    def block(self, reason, **details):
        if self.fault:
            return
        self.fault = reason
        self.fault_evidence = dict(reason=reason,last_stamp_ns={k:v[0] for k,v in self.previous.items()},**details)
        self.reason = self.fault

    def check_gap(self, now, stamp=None):
        previous = self.previous.get("lio")
        if self.fault or not previous:
            return
        gap = now - previous[1]
        if stamp is not None:
            gap = max(gap, (stamp - previous[0]) / 1e9)
        if gap <= min(self.limits["max_gap_s"], HARD_GAP_S):
            return
        if self.origin is None:
            self.first.clear()
            self.reason = "waiting_for_continuous_lio"
        elif gap > HARD_GAP_S:
            self.block("lio_stream_gap",gap_s=gap,previous_stamp_ns=previous[0],incoming_stamp_ns=stamp)
        elif self.recovery is None:
            self.recovery = {"before":previous, "first":None, "count":0, "twist_disputed":False,
                             "stable_since":None, "stable_count":0, "wheel_baseline":None, "wheel_tail":None}
            self.reason = "waiting_for_stationary_gap_witness"
        elif self.recovery["first"] is not None:
            self.block("lio_recovery_interrupted",gap_s=gap,previous_stamp_ns=previous[0],incoming_stamp_ns=stamp)

    def recovery_measurement(self, role, reference, sample):
        distance, angle = separation(reference[2], sample[2])
        self.recovery_evidence = dict(role=role, stamp_ns=sample[0], reference_stamp_ns=reference[0],
                                     distance_m=float(distance), angle_rad=float(angle),
                                     linear_mps=sample[4], angular_radps=sample[5],
                                     reference_linear_mps=reference[4], reference_angular_radps=reference[5])
        return distance <= self.limits["stationary_drift_m"] and angle <= self.limits["stationary_rotation_rad"]

    def witness_recovery_wheels(self, current):
        gap = self.recovery
        before = gap["before"]
        tail = gap["wheel_tail"]
        if tail is None:
            tail = next((r for r in reversed(self.wheel_history)
                         if r[0] <= before[0] and r[1] <= before[1]), None)
            if tail is None:
                self.block("wheel_recovery_gap",uncovered_stamp_ns=before[0])
                return False
            gap["wheel_baseline"] = tail
        for row in self.wheel_history:
            if row[0] < tail[0]:
                continue
            interval = max(row[1]-tail[1], (row[0]-tail[0])/1e9)
            stable = self.recovery_measurement("wheel", gap["wheel_baseline"], row)
            if interval > self.limits["max_gap_s"]:
                self.recovery_evidence["gap_s"] = interval
                self.block("wheel_recovery_gap",measurement=self.recovery_evidence)
                return False
            if not row[3] or not stable:
                self.block("wheel_recovery_moved",measurement=self.recovery_evidence)
                return False
            tail = row
        gap["wheel_tail"] = tail
        lag = max(current[1]-tail[1],(current[0]-tail[0])/1e9)
        if lag > self.limits["max_gap_s"]:
            self.recovery_evidence.update(gap_s=lag, target_lio_stamp_ns=current[0])
            self.block("wheel_recovery_gap",measurement=self.recovery_evidence)
            return False
        return True

    def witness_recovery(self, current):
        gap = self.recovery
        before = gap["before"]
        if not self.recovery_measurement("lio", before, current):
            self.block("lio_recovery_moved",measurement=self.recovery_evidence)
            return False
        lio_evidence = self.recovery_evidence
        if not self.witness_recovery_wheels(current):
            return False
        self.recovery_evidence = lio_evidence
        if gap["first"] is None:
            gap["first"] = current
            if not before[3]:
                gap["twist_disputed"] = True
                gap["last_twist_dispute"] = lio_evidence
        gap["count"] += 1
        if not current[3]:
            gap.update(twist_disputed=True, stable_since=None, stable_count=0, last_twist_dispute=lio_evidence)
            self.reason = "waiting_for_consistent_lio_twist"
            return False
        if gap["stable_since"] is None:
            gap["stable_since"] = current
        gap["stable_count"] += 1
        first = gap["stable_since"]
        window = min(current[1]-first[1], (current[0]-first[0])/1e9)
        duration = DISPUTED_TWIST_WINDOW_S if gap["twist_disputed"] else RECOVERY_WINDOW_S
        count = DISPUTED_TWIST_MIN_FRAMES if gap["twist_disputed"] else RECOVERY_MIN_FRAMES
        if window < duration or gap["stable_count"] < count:
            return False
        tail = gap["wheel_tail"]
        if tail[0] < first[0] or tail[1] < first[1]:
            self.block("wheel_recovery_gap",trace_start_ns=first[0],wheel_tail_stamp_ns=tail[0])
            return False
        self.last_recovery = {"before_stamp_ns":before[0], "return_stamp_ns":gap["first"][0],
                              "resume_stamp_ns":current[0], "witness_frames":gap["count"],
                              "stationary_window_s":window, "stationary_frames":gap["stable_count"],
                              "last_twist_dispute":gap.get("last_twist_dispute"), "last_measurement":lio_evidence}
        self.recoveries += 1
        self.recovery = None
        self.reason = "tracking"
        return True

    def status(self):
        return dict(schema_version=1, provider="ros_adapter.fast_livo2_pose", version="1.0.2",
                    state="BLOCKED" if self.fault else "SUSPENDED" if self.recovery else "READY" if self.origin is not None else "INITIALIZING",
                    reason=self.reason, boot_id=self.config["boot_id"], epoch=self.config["epoch"],
                    config_sha256=self.digest, source_gids=dict(self.gids),
                    anchor_stamp_ns=self.anchor_stamp_ns, installation_source_sha256=self.config["T_base_imu"]["source_sha256"],
                    last_stamp_ns={k: v[0] for k, v in self.previous.items()},
                    stationary_gap_recoveries=self.recoveries, last_stationary_gap_recovery=self.last_recovery,
                    recovery_measurement=self.recovery_evidence,fault_evidence=self.fault_evidence,
                    anchor_world_base=None if self.origin is None else {
                        "position_m":self.origin[0].tolist(), "quaternion_xyzw":self.origin[1].tolist()},
                    input_topic=self.config["input_topic"], output_topic=self.config["output_topic"])

    def observe(self, role, *, stamp, wall_ns, now, frame, child, gid, xyz, xyzw, linear, angular,
                pose_cov=None, twist_cov=None):
        if self.fault:
            return None
        self.check_gap(now, stamp if role == "lio" else None)
        if self.fault:
            return None
        if not gid:
            if self.origin is not None:
                self.block("ambiguous_" + role + "_source",stamp_ns=stamp)
            else:
                self.first.clear()
                self.reason = "waiting_for_unique_" + role
            return None
        prefix = "input" if role == "lio" else "wheel"
        if (frame, child) != (self.config[prefix + "_frame"], self.config[prefix + "_child"]):
            self.block(role + "_frame_changed",stamp_ns=stamp,frame=frame,child=child)
            return None
        if self.gids.setdefault(role, gid) != gid:
            self.block(role + "_publisher_changed",stamp_ns=stamp,source_gid=gid,expected_gid=self.gids[role])
            return None
        previous = self.previous.get(role)
        if previous and stamp < previous[0]:
            self.block(role + "_clock_reversed",stamp_ns=stamp,previous_stamp_ns=previous[0])
            return None
        age = (wall_ns - stamp) / 1e9
        if stamp <= 0 or not -self.limits["future_tolerance_s"] <= age <= self.limits["max_age_s"]:
            if self.origin is not None:
                self.block(role + "_clock_stale",stamp_ns=stamp,age_s=age)
            else:
                self.first.clear()
                self.reason = role + "_clock_stale"
            return None
        if previous and stamp == previous[0]:
            return None
        if self.origin is None and previous and max((stamp - previous[0])/1e9, now - previous[1]) > self.limits["max_gap_s"]:
            self.first.clear()
        try:
            pose = (vector(xyz, 3), quaternion(xyzw))
            v, w = vector(linear, 3), vector(angular, 3)
            if role == "lio":
                base_q = product(pose[1], inverse(self.mount_q))
                arm_world = -matrix(base_q) @ self.offset
                pose = (pose[0] + arm_world, base_q)
                w = self.mount @ w
                v = self.mount @ v + np.cross(self.offset, w)
                vector(pose_cov, 36)
                vector(twist_cov, 36)
        except (ValueError, TypeError):
            self.block(role + "_invalid_odometry",stamp_ns=stamp)
            return None
        speed, turn_rate = float(np.linalg.norm(v)), float(np.linalg.norm(w))
        stationary = speed <= self.limits["stationary_linear_mps"] and turn_rate <= self.limits["stationary_angular_radps"]
        current = self.previous[role] = (stamp, now, pose, stationary, speed, turn_rate)
        if role == "wheel":
            self.wheel_history.append(current)
            while self.wheel_history and now - self.wheel_history[0][1] > 3.:
                self.wheel_history.popleft()
            if self.origin is not None:
                return None
        if previous and role == "lio":
            distance, angle = separation(previous[2], pose)
            if distance > self.limits["max_translation_jump_m"] or angle > self.limits["max_rotation_jump_rad"]:
                self.block("lio_pose_jump",stamp_ns=stamp,distance_m=float(distance),angle_rad=float(angle))
                return None
        if self.origin is None:
            if not stationary:
                self.first.clear()
                self.reason = role + "_moving"
                return None
            start = self.first.setdefault(role, (stamp, now, pose))
            distance, angle = separation(start[2], pose)
            if distance > self.limits["stationary_drift_m"] or angle > self.limits["stationary_rotation_rad"]:
                self.first.clear()
                self.reason = role + "_not_stable"
                return None
            self.reason = "collecting_stationary_window"
            if role == "wheel" or "wheel" not in self.first:
                return None
            wheel_ns, wheel_now = self.previous["wheel"][:2]
            window = min(min(wheel_now, now) - max(a[1] for a in self.first.values()),
                         (min(wheel_ns, stamp) - max(a[0] for a in self.first.values()))/1e9)
            if (now - wheel_now > self.limits["max_gap_s"] or (wall_ns - wheel_ns)/1e9 > self.limits["max_age_s"]
                    or window < self.limits["stationary_s"]):
                return None
            self.origin = pose
            self.anchor_stamp_ns = stamp
            self.reason = "tracking"
        if self.recovery is not None and not self.witness_recovery(current):
            return None
        r = matrix(self.origin[1]).T
        return dict(position=r @ (pose[0] - self.origin[0]), orientation=product(inverse(self.origin[1]), pose[1]),
                    linear=v, angular=w, pose_cov=covariance(pose_cov, r, -r @ skew(arm_world)),
                    twist_cov=covariance(twist_cov, self.mount, skew(self.offset) @ self.mount))


def claim_epoch(directory, config, digest):
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(config["epoch"].encode()).hexdigest()
    with (directory / (key + ".json")).open("x", encoding="utf8") as file:
        json.dump({"boot_id":config["boot_id"], "epoch":config["epoch"], "config_sha256":digest}, file)
        file.flush()
        os.fsync(file.fileno())
    if os.name == "posix":
        folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def main(argv=None):
    import rclpy
    from nav_msgs.msg import Odometry
    from std_msgs.msg import String
    from rclpy.qos import qos_profile_sensor_data
    from rclpy.subscription import Subscription
    from rclpy.executors import ExternalShutdownException

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--epoch-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    raw = args.config.read_bytes()
    config = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    adapter = PoseAdapter(config, digest)
    claim_epoch(args.epoch_dir, config, digest)
    rclpy.init(args=[])
    node = rclpy.create_node("fast_livo2_vehicle_pose")
    odometry = node.create_publisher(Odometry, config["output_topic"], 10)
    status = node.create_publisher(String, config["status_topic"], 10)

    def xyz(v):
        return [v.x, v.y, v.z]

    def callback(role, topic):
        def writer():
            rows = node.get_publishers_info_by_topic(topic)
            if len(rows) != 1:
                return b""
            entry = rows[0]
            name = entry.node_namespace.rstrip("/") + "/" + entry.node_name
            expected = config["input_node" if role == "lio" else "wheel_node"]
            return bytes(entry.endpoint_gid) if name == expected else b""

        def receive(msg, info=None):
            gid = writer()
            actual = info.get("publisher_gid") if isinstance(info, dict) else getattr(info, "publisher_gid", None)
            if actual and bytes(actual).rstrip(b"\0") != gid.rstrip(b"\0"):
                gid = b""
            p, q = msg.pose.pose.position, msg.pose.pose.orientation
            stamp = msg.header.stamp
            result = adapter.observe(role, stamp=stamp.sec*10**9 + stamp.nanosec,
                                     wall_ns=node.get_clock().now().nanoseconds, now=time.monotonic(),
                                     frame=msg.header.frame_id, child=msg.child_frame_id, gid=gid.hex() if any(gid) else None,
                                     xyz=xyz(p), xyzw=[*xyz(q), q.w], linear=xyz(msg.twist.twist.linear),
                                     angular=xyz(msg.twist.twist.angular), pose_cov=msg.pose.covariance, twist_cov=msg.twist.covariance)
            if result:
                if writer() != gid:
                    adapter.block("lio_publisher_changed_during_observation")
                    return
                out = Odometry()
                out.header.stamp = stamp
                out.header.frame_id, out.child_frame_id = config["output_frame"], config["output_child"]
                out.pose.pose.position.x, out.pose.pose.position.y, out.pose.pose.position.z = result["position"].tolist()
                oq = out.pose.pose.orientation
                oq.x, oq.y, oq.z, oq.w = result["orientation"].tolist()
                for dest, key in ((out.twist.twist.linear, "linear"), (out.twist.twist.angular, "angular")):
                    dest.x, dest.y, dest.z = result[key].tolist()
                out.pose.covariance, out.twist.covariance = result["pose_cov"], result["twist_cov"]
                odometry.publish(out)
        if hasattr(Subscription, "CallbackType"):
            def with_info(msg, info):
                receive(msg, info)
            return with_info
        return lambda msg: receive(msg)

    def report():
        adapter.check_gap(time.monotonic())
        status.publish(String(data=json.dumps(adapter.status(), allow_nan=False)))

    for role, key in (("wheel", "wheel_topic"), ("lio", "input_topic")):
        node.create_subscription(Odometry, config[key], callback(role, config[key]), qos_profile_sensor_data)
    node.create_timer(.2, report)
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
