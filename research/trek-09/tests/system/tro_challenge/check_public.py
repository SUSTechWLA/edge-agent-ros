"""Run the same pre-fixed challenge through the public scoring boundary."""
import argparse
from pathlib import Path
import json

import challenge
from tests.system.tro_mission.run import scored


def via_public(row, _scene):
    try:
        answer = scored(row)
        return "pass" if answer["success"] else "reject", answer.get("failure_reason","")
    except Exception as exc:
        return "exception", type(exc).__name__


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    challenge.verdict = via_public
    result = challenge.run(args.source)
    src = "tests/system/tro_mission/run.py"
    manifest = json.loads((args.source / "manifest.json").read_bytes())
    result["recorded_public"] = manifest["sources"][src]
    result["live_public"] = challenge.code(Path(src).read_bytes())
    result["public_check"] = challenge.code(Path(__file__).read_bytes())
    with args.output.open("x",encoding="utf8") as out:
        json.dump(result,out,ensure_ascii=False,sort_keys=True,indent=1)
    print(result["live_public"], result["recorded_public"],result["protocol_hash"])
    print(result["by_group"])
    print({k:v for k,v in result["by_name"].items() if v.get("pass") or v.get("exception")})
