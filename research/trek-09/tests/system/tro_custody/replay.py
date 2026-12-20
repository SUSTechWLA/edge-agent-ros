"""Re-integrate recorded setpoints in MuJoCo. Do not invoke decision, query or scoring code."""
import argparse
import gzip
import json
from pathlib import Path
import sys

from .audit import SOURCE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--file", type=Path, default=SOURCE)
    args = parser.parse_args()
    sys.path.insert(0, str(args.fixture / "lib"))
    import mujoco
    import numpy
    from .station import Station, assets

    doc = json.loads(gzip.decompress(args.file.read_bytes()))
    if (mujoco.__version__, numpy.__version__, assets(args.fixture)) != (
            doc["mujoco"], doc["numpy"], doc["assets"]):
        raise ValueError("fixture mismatch")
    count = 0
    for row in doc["trials"]:
        rig = Station(args.fixture, row["scene"]["mass"])
        try:
            if row["initial"] != rig.measure() or row["trays"] != rig.trays:
                raise ValueError("initial state")
            for action in row["actions"]:
                for sample in action["frames"]:
                    rig.actuate(sample["targets"])
                    if rig.measure() != sample:
                        raise ValueError((row["scene"]["task"], sample["ns"]))
                    count += 1
                if action["receipt"]["command"]["stage"] == "release":
                    for check in row["inspections"]:
                        if rig.witness() != check["observation"]:
                            raise ValueError("physical witness")
                        count += 1
        finally:
            rig.close()
    print("exact simulated frame matches", count, "trials", len(doc["trials"]))


if __name__ == "__main__":
    main()
