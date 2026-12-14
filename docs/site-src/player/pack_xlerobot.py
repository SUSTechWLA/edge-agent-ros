"""SDD-119: pack an offline checkout of XLeRobot's visual geometry (no collision or control data)."""
import base64
import hashlib
import json
from pathlib import Path
import struct
import sys
import xml.etree.ElementTree as ET

PIN = "7af6d56384391a04f5e9ec4978639eb59c0bf113"
HERE = Path(__file__).resolve().parent


def vector(node, field, fallback="0 0 0"):
    return list(map(float, fallback.split() if node is None else node.get(field, fallback).split()))


def pack(path):
    raw = path.read_bytes()
    count, = struct.unpack_from("<I", raw, 80)
    if len(raw) != 84 + 50 * count:
        raise ValueError(path.name)
    unique = {}
    indices = []
    for i in range(count):
        for j in range(3):
            p = struct.unpack_from("<3f", raw, 96 + 50 * i + 12 * j)
            indices.append(unique.setdefault(p, len(unique)))
    bounds = list(zip(*unique))
    lower = list(map(min, bounds))
    step = [(max(axis) - min(axis)) / 65535 or 1 for axis in bounds]
    packed = [round((p[i] - lower[i]) / step[i]) for p in unique for i in range(3)]
    buffer = struct.pack(f"<{len(packed)+len(indices)}H", *packed, *indices)
    return dict(offset=lower, step=step, count=len(unique), data=base64.b64encode(buffer).decode(),
                sha256=hashlib.sha256(raw).hexdigest())


def main(root):
    assets = root / "simulation/Maniskill/assets/xlerobot"
    xml = (assets / "xlerobot_front.urdf").read_bytes()
    robot = ET.fromstring(xml)
    meshes, visuals, joints = {}, [], []
    for link in robot.findall("link"):
        for visual in link.findall("visual"):
            src = visual.find("geometry/mesh")
            path = assets / src.get("filename")
            if path.stem not in meshes:
                meshes[path.stem] = pack(path)
            pose = visual.find("origin")
            visuals.append([link.get("name"), path.stem, vector(pose, "xyz"), vector(pose, "rpy"),
                            vector(src, "scale", "1 1 1")])
    for joint in robot.findall("joint"):
        pose = joint.find("origin")
        joints.append([joint.get("name"), joint.find("parent").get("link"), joint.find("child").get("link"),
                       vector(pose, "xyz"), vector(pose, "rpy"), vector(joint.find("axis"), "xyz")])
    if len(meshes) != 24 or len(visuals) != 39:
        raise ValueError("unexpected XLeRobot visual assembly")
    payload = dict(revision=PIN, urdf=hashlib.sha256(xml).hexdigest(), meshes=meshes, visuals=visuals, joints=joints)
    (HERE / "xlerobot.json").write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf8", newline="\n")
    (HERE / "../../site/LICENSE-XLeRobot.txt").write_bytes((root / "LICENSE").read_bytes())


if __name__ == "__main__":
    main(Path(sys.argv[1]))
