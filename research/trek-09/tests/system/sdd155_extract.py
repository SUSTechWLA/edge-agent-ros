"""Rebuild de-identified local masks from the frozen SDD-142 strict field."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

SOURCE = "9f096621107973644660f8b19cb7f0331a59800bfab8f325fcc56a72d27611c5"
FIXTURE = Path(__file__).resolve().parents[2] / "docs/evidence/sdd155/floors.json"
DOORS = {"atrium": "E2", "detour": "Hall", "recharge": "W2"}


def checked(path, size, digest):
    if not 0 < path.stat().st_size <= size:
        raise ValueError(f"size: {path.name}")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"digest: {path.name}")
    return raw


def extract(folder):
    meta = json.loads(checked(folder / "field.json", 65536, SOURCE))
    w, h = meta["w"], meta["h"]
    free, room, heights = [checked(folder / key, w*h*scale, meta["files"][key])
                           for key, scale in (("free.bin", 1), ("room.bin", 1), ("height.bin", 2))]
    if meta["step"] != .1 or meta["profile"]["maxHeightStepMM"] != 50:
        raise ValueError("not the strict field")
    scenes = {}
    for scene, key in DOORS.items():
        door, = [entry for entry in meta["doors"] if entry["key"] == key]
        dx, dy = door["outward"]
        if (dx, dy) not in {(0, 1), (1, 0)}:
            raise ValueError("non-cardinal approach")
        # Raster row increases inward. Original site coordinates are never exported.
        def source(x, y):
            return door["inside"] + (x-80)*(dy-dx*w) - (y-25)*(dx+dy*w)
        rows = []
        for y in range(146):
            cells = []
            for x in range(161):
                i = source(x, y)
                cell = "#" if not free[i] or room[i] not in (0, door["id"]) else "." if room[i] else "~"
                cells.append(cell)
                for xx, yy in ((x-1, y), (x, y-1)):
                    if xx < 0 or yy < 0 or cell == "#":
                        continue
                    j = source(xx, yy)
                    if free[j] and abs(struct.unpack_from("<h", heights, 2*i)[0] -
                                       struct.unpack_from("<h", heights, 2*j)[0]) > 50:
                        raise ValueError("source step over 50 mm")
            rows.append("".join(cells))
        dock = [80, 25-(door["outside"]-door["inside"])//(dx+dy*w)]
        if source(*dock) != door["outside"] or rows[dock[1]][dock[0]] != "~":
            raise ValueError("outside approach")
        scenes[scene] = dict(building=key, dock=dock, grid=rows)
    return dict(schema="sdd155.local-floor.v1", source=SOURCE, sources=meta["files"],
                cell_m=.1, scenes=scenes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("field", type=Path)
    parser.add_argument("--create", type=Path, help="Write a new fixture, never replace an existing file.")
    args = parser.parse_args()
    masks = extract(args.field)
    if args.create:
        with args.create.open("x", encoding="utf-8", newline="\n") as out:
            json.dump(masks, out, indent=2)
            out.write("\n")
    elif masks != json.loads(FIXTURE.read_bytes()):
        raise ValueError("local fixture mismatch")
    for name, floor in masks["scenes"].items():
        print(name, floor["building"], sum(row.count(".") for row in floor["grid"]), "indoor cells")


if __name__ == "__main__":
    main()
