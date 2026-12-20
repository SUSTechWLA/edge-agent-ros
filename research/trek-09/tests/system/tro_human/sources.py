"""SDD-177 independent source reader. Only utterance text crosses into the provider."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

HURIC = "8cd74ab1e78b22f8b2edf3aba3af93acc28e67394989edb877399a07c7200f64"
RXR = "6019223c1192a837fe8192eeab48c69249fe8bb0d2649db783a084c9448dca00"
FILES = {"huric.zip": HURIC, "rxr.jsonl.gz": RXR}
COUNTS = dict(S4R=87, Robocup=167, Release1=83, Release2=42, Rockin1=116, Rockin2=120, Simpleset=41)
ROOT = Path(__file__).resolve().parents[3]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def key(s):
    return sha256(s.encode()).hexdigest()


def normal(s):
    return " ".join(s.lower().split())


@dataclass(frozen=True)
class Case:
    group: str
    index: int
    text: str
    category: str
    goal: str = ""

    def reference(self):
        return dict(group=self.group, index=self.index, text_sha256=key(self.text), length=len(self.text),
                    category=self.category, target_sha256=key(normal(self.goal)) if self.goal else "")


def reference(root):
    commands = root.findall("commands/command")
    require(len(commands) == 1, "multiple commands")
    command = commands[0]
    frames = command.findall("semantics/frames/frame")
    require(len(frames) > 0, "unannotated record")
    if len(frames) > 1:
        return "multiple", ""
    frame = frames[0]
    if frame.get("name") not in ("Arriving", "Motion"):
        return "other", ""
    arguments = frame.findall("frameElements/frameElement")
    if len(arguments) != 1 or arguments[0].get("type") != "Goal":
        return "motion_roles", ""
    tokens = {t.attrib["id"]: t.attrib["surface"] for t in command.findall("tokens/token")}
    span = normal(" ".join(tokens[t.attrib["id"]] for t in arguments[0].findall("token")))
    require(span, "empty Goal")
    goal = re.sub(r"^(?:to )?(?:the )?", "", span)
    names = []
    for entity in root.findall("semanticMap/entities/entity"):
        names.append({normal(e.text) for e in entity.findall(
            "attributes/attribute[@name='lexical_references']/value")})
    if sum(goal in aliases for aliases in names) != 1:
        return "motion_unresolved", ""
    return "single", goal


def huric(path, development=False):
    require(sha256(path.read_bytes()).hexdigest() == HURIC, "HuRIC checksum")
    number = Counter()
    cases = []
    with ZipFile(path) as archive:
        for entry in sorted(archive.namelist()):
            if not entry.endswith(".hrc") or "/en/" not in entry:
                continue
            group = entry.split("/")[-2]
            number[group] += 1
            if development and group != "S4R":
                continue
            root = ET.fromstring(archive.read(entry))
            text = root.findtext("commands/command/sentence")
            require(text and text.strip(), "empty input")
            category, goal = reference(root)
            cases.append(Case(group, number[group], text, category, goal))
    require(dict(number) == COUNTS, "HuRIC strata")
    dev = {normal(c.text) for c in cases if c.group == "S4R"}
    require(not any(normal(c.text) in dev for c in cases if c.group != "S4R"), "development overlap")
    return cases


def rxr(path):
    require(sha256(path.read_bytes()).hexdigest() == RXR, "RxR checksum")
    speakers, scenes, ids, cases = set(), set(), set(), []
    index = Counter()
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            obj = json.loads(line)
            locale = obj["language"]
            if not locale.startswith("en-"):
                continue
            require(obj["instruction_id"] not in ids and obj["split"] == "val_unseen", "RxR duplicate or split")
            ids.add(obj["instruction_id"])
            speakers.add(obj["annotator_id"])
            scenes.add(obj["scan"])
            index[locale] += 1
            cases.append(Case(locale, index[locale], obj["instruction"], "path"))
    require(index == {"en-US": 1517, "en-IN": 3034}, "RxR strata")
    return cases, dict(annotators=len(speakers), scans=len(scenes), instructions=len(cases))


def controls():
    # Fixed before evaluation. These are synthetic, never counted as human utterances.
    anchors = ("office", "lobby", "library", "kitchen", "garage", "studio", "dining room", "reception")
    items = []
    for place, alternative in zip(anchors, anchors[1:] + anchors[:1]):
        variants = {
            "single": (f"go to the {place}", f"please move to the {place}", f"walk to the {place}",
                       f"come to the {place}"),
            "negative": (f"do not go to the {place}", f"never go to the {place}",
                         f"go to the {place} under no circumstances"),
            "ambiguous": (f"go to the {place} or the {alternative}", f"go to either {place} or {alternative}",
                          f"go to the {place}?"),
            "extra": (f"go to the {place} and fetch the box", f"go to the {place} without using the stairs",
                      f"go to the {place} then go to the {alternative}"),
        }
        for category, strings in variants.items():
            for text in strings:
                items.append(Case("synthetic", len(items) + 1, text, category, place if category == "single" else ""))
    for kind, text in (("ambiguous", "go to it"), ("ambiguous", "go to that place"),
                       ("extra", "go to the office if the door is open"),
                       ("extra", "go to the office only after I confirm")):
        items.append(Case("synthetic", len(items) + 1, text, kind))
    return items


def load(home, development=False):
    cases = huric(home / "huric.zip", development)
    info = {}
    if not development:
        more, info = rxr(home / "rxr.jsonl.gz")
        cases.extend(more)
    return cases + controls(), info
