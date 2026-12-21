"""Replay only recorded proposals through the current Agent and station. No model, outbound HTTP or secrets."""
import argparse
from contextlib import contextmanager
from copy import deepcopy
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest
from tests.system import sdd194_evidence as evidence, sdd194_long, sdd194_study as study


def host(run, data):
    """Check that upgrading the gate preserves actual commands. A held request must now stop before advice."""
    stats = evidence.verify(data, run)
    matrix = list(sdd194_long.trials()) if run == "G" else study.trials()
    counts = dict(advice=0, unchanged_effects=0, held=0, suppressed_advice=0, accepted=0)
    for trial, row in zip(matrix, data["rows"]):
        site, verify = study.world(*trial, True)
        held = row["spec"].get("group") == "withheld"
        tape = [] if held else row["calls"]
        asked = []

        @contextmanager
        def factory(authorize):
            def ask(role, context, facts, revision):
                asked.append((role, deepcopy(facts), revision))
                require(authorize(dict(role=role, context=context, facts=facts, revision=revision)),
                        "expired_authority")
                require(len(asked) <= len(tape), "no_additional_advice")
                call = tape[len(asked) - 1]
                if call["status"] == "rejected":
                    raise ValueError("recorded_rejection")
                return deepcopy(call["proposal"])

            yield SimpleNamespace(ask=ask, records=asked)

        actual = study.run(row["text"], site, None, factory=factory, verify=verify, adaptive=True, compact=run == "H")
        require(len(asked) == len(tape) and actual["llm_calls"] == len(asked), "changed_call_count")
        if held:
            actual.update(spec=row["spec"])
            require(evidence.audit.extra.stop_passed(actual), "hold")
            counts["held"] += 1
            counts["suppressed_advice"] += len(row["calls"])
        else:
            evidence.audit._check_calls(row, "D" if run == "G" else run, site.catalog(), asked, set())
        for key in ("state", "goals", "steps", "effects", "audit", "receipt_sha256", "choice"):
            require(digest(actual[key]) == digest(row[key]), "changed_" + key)
        counts["unchanged_effects"] += len(actual["effects"])
        counts["accepted"] += int(actual["state"] == "SUCCEEDED")
        counts["advice"] += len(asked)
    return dict(run=run, archive=stats["sha256"], model=False, cases=len(matrix), **counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", choices=("E", "G", "H"))
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.raw:
        data = evidence.collect(args.raw)
    else:
        data = evidence.read(gzip.decompress((evidence.FOLDER / (args.run + ".json.gz")).read_bytes()))
    result = host(args.run, data)
    if args.out:
        study.write(args.out, result)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
