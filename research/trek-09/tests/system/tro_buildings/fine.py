"""Exploratory 48-pixel tile run. Never modify the original Halmstad geometry package."""
from argparse import ArgumentParser
from hashlib import sha256
import gzip
import json
from pathlib import Path

from . import layouts, run, review
from .layouts import BUILDINGS, ROOT, PUBLIC, require, wire

TILE = 12


def plans():
    return [p for p in run.design() if p["edit"] and p["method"] == "trek"]


def prepare(source, folder, deps, action):
    """Standalone, single-threaded command. Restore the default before computing any actions."""
    layouts.load_source(source)
    require(source.resolve() != folder.resolve(), "separate_output")
    if action == "run":
        folder.mkdir(parents=True, exist_ok=False)
        (folder/"source").mkdir()
        for item in layouts.SOURCE["files"]:
            (folder/"source"/item).write_bytes((source/"source"/item).read_bytes())
    if action in ("run", "regenerate"):
        initial = layouts.TILE
        try:
            layouts.TILE = TILE
            layouts.prepare(folder, deps, "build" if action == "run" else "check")
        finally:
            layouts.TILE = initial


def check(planned, rows, graphs):
    require(planned == plans() and len(rows) == len(planned) == 8, "incomplete")
    results = []
    for p, row in zip(planned, rows):
        g = graphs[p["building"]]
        require(g["summary"]["tile_px"] == TILE*layouts.STRIDE, "wrong_resolution")
        results.append(review.score(g, p, row))
    return results


def execute(source, folder, deps, action):
    prepare(source, folder, deps, action)
    graphs = json.loads((folder/"graphs.json").read_bytes())
    main = json.loads((PUBLIC/"summary.json").read_bytes())
    require(main["identity"] == run.identity(source), "original")
    identity = run.identity(folder)
    identity.update(fine=sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                    reviewer=sha256(Path(review.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                    tile_px=TILE*layouts.STRIDE)
    require(identity["reviewer"] == main["reviewer"], "reviewer")
    archive = folder/"fine.json.gz"
    if action in ("run", "regenerate"):
        rows = [run.trial(graphs[p["building"]], p) for p in plans()]
        payload = wire(dict(identity=identity, rows=rows))
        if action == "run":
            with archive.open("xb") as file:
                file.write(gzip.compress(payload, mtime=0))
        else:
            require(payload == gzip.decompress(archive.read_bytes()), "reproduction")
    data = json.loads(gzip.decompress(archive.read_bytes()))
    require(identity == data["identity"], "version")
    results = check(plans(), data["rows"], graphs)
    stats = {b:graphs[b]["summary"] for b in BUILDINGS}
    for b, stat in stats.items():
        require(all(main["layouts"][b][k] == stat[k] for k in
                    ("shape", "candidates", "reachable", "free_pixels", "stride_px", "components")), "changed_floor")
    summary = dict(identity=identity, layouts=stats, orders=results,
                   sha256=sha256(archive.read_bytes()).hexdigest())
    path = PUBLIC/"fine.json"
    if action == "run":
        with path.open("xb") as file:
            file.write((json.dumps(summary, indent=2)+"\n").encode())
    require(json.loads(path.read_bytes()) == summary, "result")
    for row in results:
        print(*(row[k] for k in ("building", "family", "delivered", "stations", "actions", "checked",
                                 "movements", "charges", "pixels", "missing", "extra", "halt")))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "review", "regenerate"))
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-rgb")
    args = parser.parse_args()
    execute(args.source, args.folder, args.deps, args.action)
