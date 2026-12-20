"""MuJoCo LAS test fixture. Never connected to a ROS graph or a physical device."""
from __future__ import annotations

import math
from pathlib import Path
import xml.etree.ElementTree as ET

from ros_adapter.contract import TelemetrySample
from ros_adapter.frontier_direct_control import FrontierDirectControlSession
from ros_adapter.morphology import MorphologyPort, MorphologySample


def model_for(mj, arm: Path, twin, start, *, configure=None):
    """Mount the unmodified SO101 subtree onto a two-wheel base with passive skids."""
    root = ET.parse(arm).getroot()
    root.find("compiler").set("meshdir", str(arm.parent.resolve() / "assets"))
    ET.SubElement(root, "option", timestep="0.002", integrator="implicitfast")
    world = root.find("worldbody")
    base = world.find("body")
    world.remove(base)
    # Flat local ground. Register LAS occupancy as solid geometry, including unknowns.
    ET.SubElement(world, "geom", type="plane", size="6 6 .1", friction="1 .003 .001")
    cells = 0
    for iy in range(twin.h):
        y = twin.ymin + (iy + .5) * twin.res - start[1]
        if abs(y) > 4.:
            continue
        for ix in range(twin.w):
            x = twin.xmin + (ix + .5) * twin.res - start[0]
            if -4. <= x <= 5. and twin.occ[iy*twin.w + ix] != 0:
                ET.SubElement(world, "geom", name=f"cell{cells}", type="box", pos=f"{x} {y} .5",
                              size=f"{twin.res/2} {twin.res/2} .5")
                cells += 1
    chassis = ET.SubElement(world, "body", name="mobile", pos="0 0 .081")
    ET.SubElement(chassis, "freejoint")
    ET.SubElement(chassis, "geom", type="box", size=".19 .14 .045", mass="12")
    for sign, name in ((1, "left"), (-1, "right")):
        wheel = ET.SubElement(chassis, "body", pos=f"0 {sign*.17} 0")
        ET.SubElement(wheel, "joint", name=name, type="hinge", axis="0 1 0", damping=".01")
        ET.SubElement(wheel, "geom", type="cylinder", size=".08 .022", euler="1.570796327 0 0",
                      mass=".5", friction="1.1 .002 .001")
        ET.SubElement(root.find("actuator"), "velocity", name=name, joint=name, kv="10",
                      ctrlrange="-4 4", forcerange="-5 5")
        ET.SubElement(chassis, "geom", type="sphere", pos=f"{sign*.165} 0 -.0545", size=".025",
                      mass=".1", priority="1", friction=".01 .0001 .0001")
    base.set("pos", "0 0 .055")
    chassis.append(base)
    if configure is not None:
        configure(root)
    model = mj.MjModel.from_xml_string(ET.tostring(root, encoding="unicode"))
    return model, cells


class Rig:
    def __init__(self, mj, model):
        self.mj, self.model = mj, model
        self.data = mj.MjData(model)
        self.step(0., 0., .80)
        self.start = self.xy()
        self.encoder0 = self.encoder()

    def xy(self):
        return tuple(map(float, self.data.qpos[:2]))

    def encoder(self):
        return sum(float(self.data.joint(side).qpos[0]) for side in ("left", "right")) * .04

    def step(self, v, w, seconds=.05):
        for sign, side in ((-1, "left"), (1, "right")):
            self.data.actuator(side).ctrl[0] = (v + sign * .17 * w) / .08
        self.mj.mj_step(self.model, self.data, nstep=round(seconds / self.model.opt.timestep))

    def telemetry(self):
        d = self.data
        return TelemetrySample(round(d.time*1e9), float(d.time), *self.xy(), float(d.qpos[2]), 0.,
                               math.hypot(*d.qvel[:2]), float(d.qvel[5]), min_perimeter_range_m=1.)

    def joint_trial(self, condition):
        # Only the SO-101 servo axis is exposed, in radians, not LeRobot's normalized scalar.
        manifest = dict(schema_version=1, embodiment_id="mujoco.so101.arm", label="SO-101 simulated arm",
                        morphology="manipulator_arm", hardware_platform={"compute": "simulation"},
                        safe_hold_policy="JOINT_BRAKE_HOLD", locomotion_profile="fixed_base_arm",
                        footprint={"radius_m": .5, "ground_clearance_m": 0., "emergency_stop_distance_m": .1},
                        kinematic_limits={"max_joint_vel_radps": 1.5},
                        watchdog={"command_timeout_ms": 150, "stationary_seconds": .3},
                        ros_endpoints={k: "/sim/"+k for k in ("command", "safe_command", "odometry", "stop", "status")})
        requests, records = [], []
        d = self.data
        def send(req):
            requests.append(req)
            if condition != "stuck":
                d.actuator("gripper").ctrl[0] = req.target
            return True

        def read():
            if condition == "missing":
                return None
            req = requests[-1]
            pos = float(d.joint("gripper").qpos[0])
            speed = float(d.joint("gripper").qvel[0])
            records.append([round(d.time, 6), round(pos, 8), round(speed, 8)])
            op = "old" if condition == "foreign" else req.operation_id
            return MorphologySample(op, req.lease_id, req.embodiment_id, req.dof, req.unit, "sim.encoder",
                                    float(d.time), pos, speed, abs(speed) <= .01)

        port = MorphologyPort(manifest["embodiment_id"], "gripper_angle", "rad", -.17453, 1.74533, .005, .01,
                              "sim.servo", "sim.encoder", send, read)
        session = FrontierDirectControlSession(manifest, morphology_port=port)
        rec = session.execute_primitive(
            dict(primitive="MORPHOLOGY_ACTION", reason="axis test", morphology_dof="gripper_angle",
                 morphology_target=.55), lease_id=session.acquire_lease(actor="fixture"), operation_id="joint",
            read_telemetry=self.telemetry, apply_actuation=lambda _: self.step(0., 0.), clock=lambda: float(d.time))
        return dict(case=condition, result=rec.outcome, detail=rec.detail, dispatches=len(requests), receipt=rec.to_dict(),
                    observations=records, final_rad=float(d.joint("gripper").qpos[0]))
