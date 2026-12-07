"""Attended survey handoff between the existing body lease and the native command arbiter."""
import re

from ros_adapter.contract import BodyAuthorityWire


PROPOSAL = "/edge/survey/body_proposal"
BODY_COMMAND = "/edge/body/command"
BODY_STATE = "/edge/body/state"
HEARTBEAT = "/edge/active_operation"
GUARD_STATE = "/fixed/motion_guard"
STALE_S = .25
DRIVE_LIMITS = (.18, .14, .25)


def only_endpoint(node, topic, writer, msg_type="std_msgs/msg/String"):
    return [(e.node_namespace, e.node_name, e.topic_type) for e in node.get_publishers_info_by_topic(topic)] == [
        ("/", writer, msg_type)]


def survey_graph_ready(node):
    return (only_endpoint(node, BODY_COMMAND, "edge_gateway")
            and only_endpoint(node, BODY_STATE, "edge_adapter_wheeled")
            and only_endpoint(node, PROPOSAL, "edge_adapter_wheeled")
            and only_endpoint(node, HEARTBEAT, "edge_core")
            and only_endpoint(node, GUARD_STATE, "lingao_cal_body_arbiter")
            and only_endpoint(node, "/cmd_vel", "lingao_cal_body_arbiter", "geometry_msgs/msg/Twist")
            and only_endpoint(node, "/lingao/odom", "lingao_base_driver", "nav_msgs/msg/Odometry")
            and only_endpoint(node, "/fixed/perimeter_scan", "edge_lingao_perimeter_bridge", "sensor_msgs/msg/LaserScan"))


class SurveyGuard:
    """A proposal only authorizes its original adapter grant and the confirmed survey task."""
    def __init__(self):
        self.task = None
        self.lease = None
        self.lease_at = self.proposal_at = self.heartbeat_at = float("-inf")
        self.heartbeat = ""
        self.proposal = None
        self.sequence = 0

    def state(self, wire, now):
        match = re.fullmatch(r"v1 ([a-f0-9]{32}) ([1-9][0-9]{0,18}) (quiet|ready|held) ([-\w.]{1,128})", wire)
        lease = match.groups() if match else None
        if lease and ((lease[2] == "held") != (lease[3] != "-")):
            lease = None
        if self.lease != lease:
            self.proposal = None
            self.sequence = 0
        self.lease, self.lease_at = lease, now

    def operation(self, operation, now):
        if self.heartbeat != operation:
            self.proposal = None
        self.heartbeat, self.heartbeat_at = operation, now

    def idle(self, now):
        return (self.lease is not None and 0 <= now - self.lease_at <= STALE_S
                and self.lease[2] in ("quiet", "ready")
                and self.heartbeat == "idle" and 0 <= now - self.heartbeat_at <= .35)

    def receive(self, wire, now):
        self.proposal = None
        if not wire:
            return
        try:
            p = BodyAuthorityWire.parse_command(wire)
        except ValueError:
            return
        if (p["verb"] != "drive" or self.lease != (p["boot"], str(p["epoch"]), "held", p["owner"])
                or p["seq"] <= self.sequence):
            return
        self.sequence = p["seq"]
        v, w = p["linear_x_mps"], p["angular_z_radps"]
        forward, reverse, yaw = DRIVE_LIMITS
        if -reverse <= v <= forward and abs(w) <= yaw:
            self.proposal, self.proposal_at = (v, w), now

    def velocity(self, now):
        if (not self.task or not self.proposal or now - self.proposal_at > STALE_S
                or now - self.lease_at > STALE_S or now - self.heartbeat_at > .35):
            return 0., 0.
        pattern = re.escape(self.task) + r"(?:\.step\.[1-9]\d*)?/(?:leg|reloc)/[1-9]\d*/waypoint/[1-9]\d*"
        return self.proposal if re.fullmatch(pattern, self.heartbeat) else (0., 0.)

    def expired(self, now):
        return (now - self.lease_at > STALE_S or now - self.proposal_at > STALE_S
                or now - self.heartbeat_at > .35)
