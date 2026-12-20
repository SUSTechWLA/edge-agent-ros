"""Native MuJoCo views of the original C03-trek controls, outside the experiment."""
import argparse
import gzip
import json
from pathlib import Path
import struct
import sys
import zlib

from .audit import SOURCE


def png(rgb):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    h, w, _ = rgb.shape
    header = struct.pack(">2I5B", w, h, 8, 2, 0, 0, 0)
    scan = b"".join(b"\0" + line.tobytes() for line in rgb)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(scan)) + chunk(b"IEND", b"")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--azimuth", type=float, default=-122)
    args = parser.parse_args()
    sys.path.insert(0, str(args.fixture / "lib"))
    import mujoco as mj
    from .station import Station, assets

    data = json.loads(gzip.decompress(SOURCE.read_bytes()))
    if assets(args.fixture) != data["assets"]:
        raise ValueError("assets")
    trial = next(row for row in data["trials"] if row["scene"]["task"] == "C03-trek")
    rig = Station(args.fixture, trial["scene"]["mass"])
    vis = rig.model.vis
    vis.global_.offwidth, vis.global_.offheight = 1440, 960
    vis.headlight.ambient[:] = .53
    vis.headlight.diffuse[:] = .55
    vis.headlight.specular[:] = .14
    camera = mj.MjvCamera()
    camera.azimuth, camera.elevation = args.azimuth, -24
    camera.lookat[:] = [.0388, .255, .158]
    camera.distance = .415
    args.out.mkdir(parents=True, exist_ok=False)
    with mj.Renderer(rig.model, width=1440, height=960) as renderer:
        def save(label):
            renderer.update_scene(rig.data, camera=camera)
            name = args.out / f"C03-{rig.clock()//1000000:04d}-{label}.png"
            name.write_bytes(png(renderer.render()))
        save("initial")
        for action in trial["actions"]:
            stage = action["receipt"]["command"]["stage"]
            for frame in action["frames"]:
                rig.actuate(frame["targets"])
                if rig.measure() != frame:
                    raise ValueError(frame["ns"])
            save(stage)
            if stage == "release" and rig.witness() != trial["inspections"][0]["observation"]:
                raise ValueError("inspection")
    rig.close()


if __name__ == "__main__":
    main()
