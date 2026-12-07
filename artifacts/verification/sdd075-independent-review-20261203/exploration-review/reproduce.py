"""SDD-075 local defensive checks using synthetic sensors and a temporary task store.

Run from the checkout with scripts/project-python.ps1 -B <path to this file>.
The default prints results. Pass --write to regenerate the adjacent JSON.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from edge_contracts.gnss_enu import enu_to_lla
from exploration.survey_providers import MapStore
from exploration.survey_session import LOAD, Survey
from perception.manual_hd_map import build_manual_hd_publication_payload
from test_outdoor_gnss_relocalization import _build_stage1_calibration


def collection():
    origin = [31., 121., 5.]
    poses, gnss = [], []
    for i in range(66):
        x, y = i * .3, math.sin(i / 14.)
        yaw = math.atan2(math.cos(i / 14.) / 14., .3)
        # Forward model for the fixture antenna. Its lever is removed only from the negative case.
        llh = enu_to_lla(x - .08*math.cos(yaw), y - .08*math.sin(yaw), 5., origin)
        stamp = 500. + i * .4
        poses.append(dict(stamp_s=stamp, x=x, y=y, yaw=yaw))
        gnss.append(dict(stamp_s=stamp, latitude=llh[0], longitude=llh[1], altitude=llh[2], fix_quality=4))
    return dict(poses_odom=poses, gnss_samples=gnss, origin_lla=origin, robot_id="synthetic-review-rover",
                map_id="synthetic-map", operation_id="synthetic-review/publish/1",
                require_verified_calibration=True, points_livo_frame=[(p["x"],p["y"],0.) for p in poses])


def missing_lever(inputs, complete_record):
    incomplete = dict(complete_record)
    del incomplete["gnss_extrinsics"]
    try:
        outcome = build_manual_hd_publication_payload(calibration_record_or_path=incomplete, **inputs)
    except ValueError as error:
        return dict(reproduced=False, refused=str(error))
    return dict(reproduced=True, required_verified=True, supplied_gnss_extrinsics=False,
                accepted_calibration_id=outcome["calibration_id"],
                used_gnss_anchors=outcome["rectification_summary"]["gnss_anchor_count"])


def invalid_alignment(survey):
    row = survey.create("synthetic-reloc", "synthetic-reloc/step/1", "relocalize",
                        {}, "relocalize", "outdoor", version="1")
    source = {"map_ref":{"id":"synthetic-map", "revision":"a"*64}, "enu_origin":[31.,121.,5.]}
    snapshot = {"pose":{"x":1., "y":2., "yaw":0., "frame":"explore_odom"},
                "grid":{"frame":"explore_odom"},
                "localization":{"aligned":True, "t_map_odom":[1.,"invalid",3.], "enu_origin":[0.,0.,0.]}}
    try:
        result = survey._ensure_global_relocalized(row, snapshot, source)
    except ValueError as error:
        return dict(reproduced=False, refused=str(error))
    receipt = row.get("relocalization_receipt") or {}
    return dict(reproduced=(result == "aligned" and receipt.get("aligned") is True),
                received_transform=snapshot["localization"]["t_map_odom"], result=result,
                reported_transform=receipt.get("t_map_odom"), reported_std_m=receipt.get("pos_std_m"),
                reported_std_deg=receipt.get("yaw_std_deg"))


def registration_collision(survey, store, payload, reopen):
    ref = store.publish(payload)["map_ref"]
    # Supply the actual map.load result in-process. No ROS, network calls or motor can run.
    def local_service(row, name, body):
        if name != LOAD:
            raise AssertionError("unexpected service " + name)
        return store.load(body)
    survey.service = local_service
    key = ref["id"]
    row = survey.create(key, key+"/step/1", "synthetic navigation", {}, "navigate", "fixture", version="6")
    op = key + "/leg/1"
    row.update(status="RUNNING", active={"id":op})
    survey.rows[key] = row
    survey.save()
    before = reopen().rows[key]
    assert before["active"]["id"] == op and before["kind"] == "navigate"
    try:
        result = survey.register_hd_map({"map_ref":ref, "promote":True})["status"]
    except ValueError as error:
        result = str(error)
    after = reopen().rows[key]
    after_op = (after.get("active") or {}).get("id")
    return dict(reproduced=(result=="ok" and after_op!=op), register_result=result,
                previous_kind=before["kind"], previous_operation=op, reopened_kind=after["kind"],
                reopened_operation=after_op)


def run():
    inputs = collection()
    cal = _build_stage1_calibration(robot_id=inputs["robot_id"])
    positive = build_manual_hd_publication_payload(calibration_record_or_path=cal, **inputs)
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        def reopen():
            return Survey(object(), {}, directory/"sessions.json", directory, "in-process-only")
        survey = reopen()
        cases = dict(invalid_alignment=invalid_alignment(survey),
                     registration_collision=registration_collision(survey, MapStore(directory/"maps"),positive,reopen),
                     missing_gnss_lever=missing_lever(inputs,cal))
    files = ("edge_contracts/hd_map_tiles.py","edge_contracts/calibration_registry.py",
             "perception/manual_hd_map.py","exploration/survey_session.py","exploration/survey_providers.py",
             "tests/test_outdoor_gnss_relocalization.py")
    return dict(scope="synthetic, in-process, no ROS or network", cases=cases,
                inputs_sha256={f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in files})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write",action="store_true")
    args = parser.parse_args()
    data = json.dumps(run(), sort_keys=True, indent=2) + "\n"
    if args.write:
        Path(__file__).with_name("summary.json").write_text(data, encoding="utf-8",newline="\n")
    print(data,end="")
