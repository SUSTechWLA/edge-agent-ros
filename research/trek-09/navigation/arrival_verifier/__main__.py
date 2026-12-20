"""Offline station bundle preparation or local read-only verification."""
import argparse
from pathlib import Path

from .provider import Server, Verifier
from .site import ID, PORT, artifacts, prepare, read_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", nargs=3, metavar=("APPROVED_SITE", "NEW_DIRECTORY", "RUNTIME"))
    parser.add_argument("--directory", type=Path, default=Path("/run/edge-patrol"))
    args = parser.parse_args()
    if args.prepare:
        print(prepare(*args.prepare))
        return
    site = read_json(args.directory / "site.json")
    for name, data in artifacts(site).items():
        path = args.directory / ("runtime" if name == f"{ID}.json" else "") / name
        if data != read_json(path):
            raise ValueError("station bundle discrepancy")
    with Server(("127.0.0.1", PORT), Verifier(site)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
