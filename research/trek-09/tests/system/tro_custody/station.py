"""SDD-170. Two simultaneous physical trays on the SDD-107 SO-101 bench."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from tests.system import sdd107_station as arm
from tests.system.sdd106_arm_fixture import model_for

ROOT = Path(__file__).resolve().parents[3]
PANS = {"drop": .48, "other": -.343}


def assets(home):
    inputs = json.loads((ROOT / "artifacts/verification/sdd106/paired.json").read_bytes())["inputs"]
    inputs.pop("occ_i8.bin")
    for name, expected in inputs.items():
        src = (home / "assets" if name.endswith(".stl") else home) / name
        if sha256(src.read_bytes()).hexdigest() != expected:
            raise ValueError(name)
    return inputs


def bench(root, mass):
    arm.fixture(root, 0., PANS["drop"], 0., mass, .5)
    world = root.find("worldbody")
    dx = arm.centre(PANS["other"])[0] - arm.centre(PANS["drop"])[0]
    for geom in list(world.findall("geom")):
        if not geom.get("name", "").startswith("drop"):
            continue
        other = deepcopy(geom)
        other.set("name", geom.get("name").replace("drop", "other"))
        x, y, z = map(float, geom.get("pos").split())
        other.set("pos", arm.fmt((x + dx, y, z)))
        world.append(other)


class Station(arm.Station):
    def __init__(self, home, mass):
        import mujoco as mj

        # Reuse the original plane assembly without LAS cells or private terrain data.
        model, _ = model_for(mj, home / "so101_new_calib.xml", SimpleNamespace(h=0), (0, 0),
                             configure=lambda root: bench(root, mass))
        arm.MobileRig.__init__(self, mj, model)
        self.renderer = None
        self.initial = self.data.body("item").xpos.copy()
        self.trays = {k: self.data.geom(k).xpos.tolist() for k in PANS}

    def measure(self):
        item = self.data.body("item")
        return dict(ns=self.clock(), xyz=item.xpos.tolist(), quat=item.xquat.tolist(),
                    contacts=self.contacts(), joints=self.state(), targets=self.controls())

    def execute(self, cmd):
        target = arm.waypoint(cmd["stage"], 0., PANS[cmd["goal"]], 0.)
        if any(not a <= x <= b for (a, b), x in zip(self.model.actuator_ctrlrange[:6], target)):
            raise ValueError("joint limits")
        frames = []
        for q in arm.interpolate(self.controls(), target):
            self.actuate(q)
            frames.append(self.measure())
        return frames

    def witness(self):
        self.step(0., 0., .05)
        return self.measure()
