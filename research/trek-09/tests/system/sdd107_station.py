"""Isolated SO-101 station on the native SDD-106 LAS terrain. No device access."""
from __future__ import annotations

import math
from pathlib import Path
import xml.etree.ElementTree as ET

from tests.system.sdd106_evolution import (RealLasFieldTwinData, select_lane, TRAIN, VALID, NORTH, GATE,
                                            checked_assets)
from tests.system.sdd106_payload import JOINTS, HIGH, LOW, OPEN, CLOSED, pose, MobileRig, configure_scene, model_for

STAGES = ("reach", "grasp", "lift", "align", "lower", "release", "retreat")
STEPS = 18
TRAY = .10
CAMERA = 96


def centre(pan, setback=0.):
    radius=.270-setback
    return .0388353 + radius*math.sin(pan), radius*math.cos(pan)


def fmt(values):
    return " ".join(str(float(x)) for x in values)


def fixture(root, start_pan, end_pan, angle, mass, tint, pickup_depth=0., place_depth=0., narrow=False):
    """One workbench with pickup and a narrow, rotatable target slot."""
    x,y = centre(start_pan,pickup_depth)
    tx,ty = centre(end_pan,place_depth)
    configure_scene(root, pickup=x-.03901, carry=tx-x, width=.037, mass=mass)
    world = root.find("worldbody")
    for name,u,v in (("pickup",x,y), ("drop",tx,ty)):
        geom = world.find("geom[@name='"+name+"']")
        offset = pickup_depth if name=="pickup" else place_depth
        geom.set("size",".044 .020 .05" if narrow or offset else ".044 .054 .05")
        geom.set("pos",fmt([u,v,.05]))
    item = world.find("body[@name='item']")
    item.set("pos",fmt([x,y,TRAY+.0181]))
    item.set("euler",fmt([0,0,-start_pan]))
    item.find("geom").set("rgba",fmt([.76+.21*tint,.08+.08*tint,.05,1]))
    for name in ("pickup","drop"):
        world.find("geom[@name='"+name+"']").set("rgba",fmt([.16+.24*tint,.21+.17*tint,.32+.15*tint,1]))
    # Key on the +x end breaks the 180-degree symmetry.
    ET.SubElement(item,"geom",name="key",type="box",pos=".021 0 .003",size=".003 .007 .011",
                  mass=".0009",rgba="1 .54 .02 1")
    co,si = math.cos(angle),math.sin(angle)
    for j in (-1,1):
        ET.SubElement(world,"geom",type="box",name="drop_rail"+str(j),
                      size=".035 .0028 .005",pos=fmt([tx-si*j*.025,ty+co*j*.025,TRAY+.005]),
                      euler=fmt([0,0,angle]),rgba=".06 .75 .86 1")
        ET.SubElement(world,"geom",type="cylinder",name="drop_end"+str(j),
                      size=".006 .002",pos=fmt([tx+j*.035*co,ty+j*.035*si,TRAY+.002]),
                      rgba=".12 .98 .08 1" if j>0 else ".96 .06 .94 1")
    body=root.find(".//body[@name='mobile']")
    ET.SubElement(body,"camera",name="front",pos=".0388 .465 .53",xyaxes="1 0 0 0 .912 -.41",fovy="29")
    wrist=root.find(".//body[@name='gripper']")
    ET.SubElement(wrist,"camera",name="wrist",pos="-.09 0 .032",xyaxes="0 1 0 -.819 0 -.574",fovy="64")


class Station(MobileRig):
    def __init__(self, home, site, start_pan, end_pan, angle, mass=.023, tint=.5, render=True, pickup_depth=0., place_depth=0., narrow=False):
        import mujoco as mj
        twin=RealLasFieldTwinData(Path(home)/"twin")
        self.start_xy=select_lane(twin,site)
        model,self.cells=model_for(mj,Path(home)/"so101_new_calib.xml",twin,self.start_xy,
            configure=lambda root:fixture(root,start_pan,end_pan,angle,mass,tint,pickup_depth,place_depth,narrow))
        super().__init__(mj,model)
        self.renderer=mj.Renderer(model,width=CAMERA,height=CAMERA) if render else None
        self.limits=model.actuator_ctrlrange[:6].tolist()
        self.initial=self.data.body("item").xpos.copy()

    def contacts(self):
        parts = {self.model.geom(name).id for name in ("cargo","key")}
        return sorted({self.model.geom(int(b if a in parts else a)).name
                       for a,b in self.data.contact.geom if (a in parts) != (b in parts)})

    def clock(self):
        return round(self.data.time*1e9)

    def state(self):
        return [float(self.data.joint(k).qpos[0]) for k in JOINTS]

    def controls(self):
        return [float(self.data.actuator(k).ctrl[0]) for k in JOINTS]

    def actuate(self, targets):
        for k,q in zip(JOINTS,targets):
            self.data.actuator(k).ctrl[0]=q
        self.step(0.,0.,.05)

    def eyes(self):
        frames=[]
        for camera in ("front","wrist"):
            self.renderer.update_scene(self.data,camera=camera)
            light=self.renderer.scene.lights[0]
            light.ambient[:]=.56
            light.diffuse[:]=.48
            frames.append(self.renderer.render().copy())
        return frames

    def close(self):
        if self.renderer:
            self.renderer.close()


def waypoint(stage, pickup, goal, yaw):
    carry = stage in ("align","lower","release","retreat")
    q=list(pose(HIGH if stage in ("lift","align","retreat") else LOW,
                OPEN if stage in ("reach","release","retreat") else CLOSED))
    if stage in ("lower","release"):
        q=list(pose(tuple(a+.18*(b-a) for a,b in zip(LOW,HIGH)),q[5]))
    q[0]+=goal if carry else pickup
    if carry:
        q[4]+=yaw+goal
    return q


def interpolate(start, end):
    for step in range(1,STEPS+1):
        blend=(1-math.cos(math.pi*min(step/12,1)))*.5
        yield [a+(b-a)*blend for a,b in zip(start,end)]


def measure(rig):
    d=rig.data
    pos=d.body("item").xpos
    goal=d.geom("drop").xpos
    yaw=math.atan2(d.body("item").xmat[3],d.body("item").xmat[0])
    dest=math.atan2(d.geom("drop_rail1").xmat[3],d.geom("drop_rail1").xmat[0])
    return dict(ns=rig.clock(),yaw=yaw,dest=dest,initial_z=float(rig.initial[2]),xyz=pos.tolist(),goal=goal.tolist(),contacts=rig.contacts(),
                angle_error_deg=round(abs(math.degrees(math.remainder(yaw-dest,2*math.pi))),4),
                position_error_mm=round(1000*math.dist(pos[:2],goal[:2]),4),
                height_mm=round(1000*(float(pos[2])-float(rig.initial[2])),4))
