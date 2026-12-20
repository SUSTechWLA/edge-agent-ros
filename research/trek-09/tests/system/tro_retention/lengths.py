"""Post hoc paired layout bootstrap for route length, no independent-row assumption."""
import argparse
import json
from pathlib import Path
import random

from .__main__ import load_records, require
from .layout import QUERIES, TEST


def describe(records):
    pairs, longer = [], 0
    for item in records:
        routes = {(r["query"], r["arm"]): r["length_m"] for r in item["rows"]
                  if r["condition"] == "open" and r["valid"]}
        require(all((q, a) in routes for q in QUERIES for a in ("fresh", "updated")), "missing_length")
        longer += sum(routes[q, "updated"] > routes[q, "fresh"] for q in QUERIES)
        pairs.append(tuple(sum(routes[q, a] for q in QUERIES) for a in ("fresh", "updated")))
    require(len(pairs) == len(TEST), "layout_count")

    def excess(sample):
        fresh, updated = zip(*sample)
        return 100*(sum(updated)/sum(fresh)-1)

    rng = random.Random(169)
    boot = sorted(excess(rng.choices(pairs, k=len(pairs))) for _ in range(10000))
    return dict(maps=len(pairs), longer_maps=sum(b > a for a, b in pairs), longer_queries=longer,
                percent=round(excess(pairs), 4), paired_map_bootstrap_95=[round(boot[i], 4) for i in (249, 9749)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(describe(load_records(parser.parse_args().directory)[1])))
