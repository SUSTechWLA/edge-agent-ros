"""LAS mobile manipulation experiment. No hardware or ROS bindings."""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET

from frontier_harness.delivery_program import fine_alignment
from tests.system.sdd106_arm_fixture import Rig
from tests.system.sdd106_terrain import model_for

PICK = .46
CARRY = .85
X_TOOL = .03901
Y_TOOL = .270
DECK = .10
HALF_HEIGHT = .018
OPEN, CLOSED = .52, -.07
HIGH, LOW = (.737, -.767), (.82, -.50)
JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper")


def pose(pair, aperture):
    a, b = pair
    return (-math.pi / 2, a, b, math.pi / 2 - a - b, .04868, aperture)


def configure_scene(root, *, pickup=PICK, carry=CARRY, mass=.023, width=.024, chassis_mass=12., slippery=False):
    # Approximate the two opposing pads separately. A convex hull of the original
    # concave palm collides with the payload in the open gap. Keep the visual meshes.
    root.find('option').attrib.update(cone="elliptic", impratio="10")
    actuator = root.find("./actuator/position[@name='gripper']")
    actuator.attrib.update(kp="15", kv="1", forcerange="-.5 .5")
    root.find(".//body[@name='mobile']/geom").set("mass", str(chassis_mass))
    for link, name, pos, quat in (
        ("gripper", "fixed", "-.0125 0 -.091", "1 0 0 0"),
        ("moving_jaw_so101_v1", "moving", "-.0108 -.06674 .0188", ".9971888 0 0 -.0749297"),
    ):
        body = root.find(f".//body[@name='{link}']")
        for geom in body.findall("geom[@class='collision']"):
            if geom.get("mesh") != "sts3215_03a_v1":
                body.remove(geom)
        size = ".003 .009 .013" if name == "fixed" else ".003 .013 .009"
        ET.SubElement(body, "geom", name=name, type="box", size=size, pos=pos, quat=quat,
                      friction=".001 .00001 .00001" if slippery else "1.4 .003 .0002", condim="4", solref=".006 1", priority="2")

    world = root.find("worldbody")
    for name, x in (("pickup", pickup), ("drop", pickup + carry)):
        ET.SubElement(world, "geom", type="box", name=name, pos=f"{x+X_TOOL} {Y_TOOL} {DECK/2}",
                      size=f".092 .059 {DECK/2}", rgba=".25 .4 .54 1")
    sensors = ET.SubElement(root, "sensor")
    for name, kind in (("mobile", "xbody"), ("item", "xbody"), ("pickup", "geom"), ("drop", "geom")):
        ET.SubElement(sensors, "framepos", name=name, objtype=kind, objname=name)
    ET.SubElement(sensors, "framexaxis", name="forward", objtype="xbody", objname="mobile")
    item = ET.SubElement(world, "body", name="item", pos=f"{pickup+X_TOOL} {Y_TOOL} {DECK+HALF_HEIGHT+.0001}")
    ET.SubElement(item, "freejoint")
    ET.SubElement(item, "geom", name="cargo", type="box", size=f"{width/2} .013 {HALF_HEIGHT}",
                  mass=str(mass), rgba=".8 .12 .08 1", solref=".006 1")


class MobileRig(Rig):
    def __init__(self, mj, model):
        self.mj, self.model = mj, model
        self.data = mj.MjData(model)
        for name, target in zip(JOINTS, pose(HIGH, OPEN)):
            self.data.joint(name).qpos[0] = target
            self.data.actuator(name).ctrl[0] = target
        self.step(0., 0., .50)
        self.encoder0 = self.encoder()
        self.start = self.xy()

    def step(self, v, w, seconds=.05):
        if v:
            x, y, _ = self.data.sensor("forward").data
            lateral = float(self.data.sensor("mobile").data[1])
            w = max(-.25, min(.25, -3.*math.atan2(y, x)-math.copysign(8.,v)*lateral))
        super().step(v, w, seconds)

    def contacts(self):
        cargo = self.model.geom("cargo").id
        return sorted({self.model.geom(int(a if b == cargo else b)).name
                       for a, b in self.data.contact.geom if cargo in (a, b)})

    def servo(self, pair, aperture, active):
        initial = [float(self.data.actuator(k).ctrl[0]) for k in JOINTS]
        for i in range(1, 31):
            if not active():
                return False
            blend = (1 - math.cos(math.pi*i/30)) / 2
            for k, a, b in zip(JOINTS, initial, pose(pair, aperture)):
                self.data.actuator(k).ctrl[0] = a + (b - a)*blend
            self.step(0., 0., .02)
        self.step(0., 0., .28)
        return True


class DeliveryPorts:
    """Actuation and station sensors. No score, split or learner in this adapter."""

    def __init__(self, rig, twin, start, *, tag, destination="drop", fault="", teaching=False, adaptive=False):
        self.rig, self.twin, self.start = rig, twin, start
        self.tag, self.destination = tag, destination
        self.fault, self.teaching = fault, teaching
        self.adaptive = adaptive
        self.receipts, self.readings, self.path = {}, [], []
        self.executed_correction = None
        self.denial = ""
        self.slow_steps = 0
        self.guard = None  # Bound to the owning Delivery before admission.

    def _clock(self):
        return round(self.rig.data.time * 1e9)

    def _marker(self, name):
        return tuple(round(float(v), 3) for v in self.rig.data.sensor(name).data)

    def _residual(self, station):
        return self._marker(station)[0] - self._marker("mobile")[0] - X_TOOL

    def _drive(self, active, target, *, slow=False):
        rig = self.rig
        samples = []
        for _ in range(450):
            distance = rig.encoder() - rig.encoder0
            remaining = target - distance
            if abs(remaining) <= .0008:
                break
            x, y, _ = self._marker("mobile")
            wx, wy = self.start[0]+x, self.start[1]+y
            direction = 1 if remaining > 0 else -1
            scan = self.twin.raycast_scan(wx, wy, 0. if direction > 0 else math.pi,
                                          num_rays=24, range_max=.75, lidar_offset_x=0.)
            blocked = min(scan[11:14]) < .36 or any(
                self.twin.is_occupied(wx + direction*dx, wy+dy)
                for dx in (.15, .25, .36) for dy in (-.22, 0., .22))
            if blocked or not active():
                self.denial = "blocked" if blocked else "revoked"
                break
            self.slow_steps += int(slow)
            speed = min(abs(remaining)*8, .03 if slow else .16)
            rig.step(direction * speed, 0.)
            samples.append(self._frame())
        else:
            self.denial = "travel_budget"
        rig.step(0., 0., .3)
        self.path.extend(samples[::10])
        if samples and (len(samples) - 1) % 10:
            self.path.append(samples[-1])
        return not self.denial

    def _frame(self):
        d = self.rig.data
        return dict(stage=self.stage, ns=self._clock(), base=[round(float(x), 7) for x in d.body("mobile").xpos],
                    item=[round(float(x), 7) for x in d.body("item").xpos],
                    speed=round(float(math.hypot(*d.qvel[:2])), 7),
                    yaw_rate=round(float(d.qvel[5]), 7), contacts=self.rig.contacts())

    def execute(self, cmd):
        if not self.guard.check(cmd):
            return None
        def active():
            return self.guard.active(cmd)
        stage = cmd["stage"]
        self.stage = stage
        if stage == "approach":
            target = PICK + cmd["correction_m"]
            ok = self._drive(active, target)
            if ok and self.teaching:
                # A supervised slow fine approach uses a fresh station fiducial.
                # Train on actual wheel travel, never on configured scene bias.
                for _ in range(3):
                    error = self._residual("pickup")
                    if abs(error) < .002:
                        break
                    target = self.rig.encoder() - self.rig.encoder0 + error
                    if not self._drive(active, target, slow=True):
                        ok = False
                        break
            if ok and self.adaptive:
                for attempt in range(4):
                    delta = fine_alignment(self._residual("pickup"), age_s=0., step=attempt, enabled=True)
                    if delta is None:
                        self.denial = "alignment_unavailable"
                        ok = False
                        break
                    if not delta:
                        break
                    target = self.rig.encoder()-self.rig.encoder0+delta
                    if not self._drive(active, target, slow=True):
                        ok = False
                        break
            self.executed_correction = round(self.rig.encoder()-self.rig.encoder0-PICK, 7)
        elif stage == "transport":
            remaining = self._residual("drop")
            if self.fault == "misroute":
                remaining -= .15
            target = self.rig.encoder() - self.rig.encoder0 + remaining
            ok = self._drive(active, target)
        else:
            pair = HIGH if stage in ("lift", "retreat") else LOW
            opening = stage in ("reach", "release", "retreat") or self.fault == "empty"
            ok = self.rig.servo(pair, OPEN if opening else CLOSED, active)
        self.completed = ok
        receipt = dict(cmd, source_id="sim.controller", accepted=True, terminal_ns=self._clock())
        self.receipts[cmd["operation_id"]] = receipt
        if stage == "release" and self.fault == "lost_ack":
            return None
        return receipt

    def observe(self, cmd):
        stage = cmd["stage"]
        rig = self.rig
        frames = []
        for _ in range(3):
            rig.step(0., 0., .04)
            frames.append(self._frame())
        self.readings.append(dict(stage=stage, ns=frames[-1]["ns"], frames=frames))
        if self.fault == "missing" and stage == "retreat":
            return None
        # This uses simulated sensors. Independent offline scoring reads body
        # states and contacts without consulting these terminal decisions.
        stable = all(f["speed"] < .02 and abs(f["yaw_rate"]) < .02 for f in frames)
        x, y, z = self._marker("item")
        goal = self._marker("drop")
        gripping = {"fixed", "moving"} <= set(rig.contacts())
        released = float(rig.data.joint("gripper").qpos[0]) > .38
        # Raw height is in the LAS-aligned local world. Arrival on the tray
        # uses the tray marker height, not a universal horizontal plane.
        above_chassis = z - self._marker("mobile")[2]
        above_tray = z - (goal[2] + DECK/2)
        checks = {
            "approach": abs(self._residual("pickup")) < .016,
            "reach": abs(float(rig.data.joint("shoulder_lift").qpos[0]) - LOW[0]) < .01,
            "grasp": gripping,
            "lift": gripping and above_chassis > .070,
            "transport": gripping and above_chassis > .070 and abs(self._residual("drop")) < .036,
            "lower": gripping and above_tray < .03,
            "release": released,
            "retreat": released and not gripping and "drop" in rig.contacts()
                       and abs(above_tray-HALF_HEIGHT) < .004 and math.hypot(x-goal[0], y-goal[1]) < .037,
        }
        good = bool(stable and self.completed and checks[stage])
        if not good and not self.denial:
            self.denial = stage + "_postcondition"
        return dict(cmd, stamp_ns=self._clock(), source_id="sim.observer", verified=good,
                    stationary_samples=3 if stable else 0, observed_object_id=self.tag,
                    observed_destination_id=self.destination, delivered=good and stage == "retreat")

    def lookup(self, cmd):
        return self.receipts.get(cmd["operation_id"])
