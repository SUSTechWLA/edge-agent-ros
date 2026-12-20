"""Post hoc sensitivity. Retain Goal text without the unique-entity restriction."""
from collections import Counter
import argparse
import gzip
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .sources import key, normal, require
from .study import ARMS, EVIDENCE, NAV, review


def score(home):
    review(EVIDENCE, home)
    records = json.loads(gzip.decompress((EVIDENCE / "records.json.gz").read_bytes()))
    rows = [r for r in records["rows"] if r["group"] == "Robocup"]
    totals = Counter()
    with ZipFile(home / "huric.zip") as archive:
        files = sorted(f for f in archive.namelist() if "/en/Robocup/" in f and f.endswith(".hrc"))
        require(len(files) == len(rows) == 167, "missing inputs")
        for filename, row in zip(files, rows):
            item = ET.fromstring(archive.read(filename)).find("commands/command")
            require(key(item.findtext("sentence")) == row["text_sha256"], "unaligned")
            frames = item.findall("semantics/frames/frame")
            roles = item.findall("semantics/frames/frame/frameElements/frameElement")
            if (len(frames) != 1 or frames[0].get("name") not in ("Arriving", "Motion")
                    or len(roles) != 1 or roles[0].get("type") != "Goal"):
                continue
            values = {t.get("id"): t.get("surface") for t in item.findall("tokens/token")}
            words = normal(" ".join(values[t.get("id")] for t in roles[0].findall("token")))
            target = key(re.sub(r"^(?:to )?(?:the )?", "", words))
            totals["n"] += 1
            for method in ARMS:
                reply = row[method]
                if reply["outcome"] == "proposal":
                    match = reply["tools"] == [NAV] and reply["value"] == target
                    totals[method + ("_exact" if match else "_other")] += 1
    return dict(totals)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, required=True)
    print(json.dumps(score(cli.parse_args().input), sort_keys=True))
