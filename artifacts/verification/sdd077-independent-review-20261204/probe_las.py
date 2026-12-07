"""Synthetic LAS review input; no ROS, vehicle connection or private field scan."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_orin_nx_consolidation_and_las_field import _write_synthetic_las
from perception.las_field_importer import compile_las_field_map
from edge_contracts.occupancy import Grid


def main():
    # A measured horizontal plane with a 1 m x 1 m unobserved patch. No objects,
    # photographs, camera poses or camera timestamps are supplied.
    ox, oy = 554844.0, 3312825.0
    points = [(ox + i * .25, oy + j * .25, 16.0)
              for i in range(-56, 57) for j in range(-56, 57)
              if not (0 <= i <= 3 and 0 <= j <= 3)]
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "synthetic_flat_plane.las"
        _write_synthetic_las(source, points)
        built = compile_las_field_map(source, map_id="audit-flat-missing-cell",
                                      crop_bounds=[-14., -14., 14., 14.], hd_resolution_m=.25)
        payload = built["publication_payload"]
        grid = Grid(payload["grid"])
        actual = int(grid.cells[grid.index([.375, .375])])
        result = {
            "scope": "Synthetic LAS file, local in-process compiler. No sensor, vehicle or external network.",
            "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                              for name in ("perception/las_field_importer.py", "edge_contracts/occupancy.py",
                                           "tests/test_orin_nx_consolidation_and_las_field.py")},
            "input": {"points": len(points), "ground_returns_in_patch": 0,
                      "unobserved_patch_bounds": [0, 0, 1, 1], "camera_observations": 0,
                      "objects_above_plane": 0},
            "unobserved_ground": {"probe_xy": [.375, .375], "expected_occupancy": -1,
                                  "actual_occupancy": actual, "bug_reproduced": actual == 0},
            "semantic": [{"name": item["name"], "state": item["state"], "reason": item["reason"],
                          "source_ids": [o["source_id"] for o in item["observations"]],
                          "confidence": [o["confidence"] for o in item["observations"]],
                          "timestamps_s": [o["stamp_s"] for o in item["observations"]]}
                         for item in payload["semantic"]],
            "interpretation": "Geometric labels may be hypotheses; fabricated independent camera observations cannot verify them. Missing ground observations do not establish free space."
        }
    destination = Path(__file__).with_name("las-result.json")
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"result": str(destination), "unknown_became_free": actual == 0,
                      "confirmed_landmarks_without_camera": len(result["semantic"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
