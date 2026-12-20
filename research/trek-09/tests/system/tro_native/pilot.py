"""Isolated probe and two diagnostic orders. No formal results."""
import asyncio
from pathlib import Path
import sys
from .site import design, compact
from .driver import initialize, identity, phy


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True)
    initialize(Path(".ci-results/tro-rua/phy"), Path(".ci-results/tro-native/deps"))
    print(identity(), flush=True)
    for spec in design(True):
        row = asyncio.run(phy(spec))
        (out/(spec["trial_id"]+".json")).write_text(compact(row), encoding="utf8")
        print(row["trial_id"], row["halt"], row["elapsed"], row["native"], len(row["calls"]),
              row["calls"][:2], row["attempts"][:4], flush=True)
