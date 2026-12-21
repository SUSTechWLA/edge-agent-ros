"""SDD-183. Read a deployment-pinned, data-only language snapshot. No action authority."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

from edge_contracts.live_mission import parse, require

VERSION = "trek.mission-induction/1.0.0"
LIMIT = 128 * 1024
SPLITTERS = ("和", "与", "、", "及")
# The deployment also reviews literal phrasing. Only explicit, local labels may fill slots.
_UNSAFE = re.compile(r"[?？!！]|[勿别禁若莫等停]|不要|不许|不准|不可|不能|不得|不必|请问|如果|假如|除非|一旦|"
                     r"先不|暂缓|取消|改成|改为|拿走|送到|交给|送给|带走|取回|忽略|跳过|确认后|批准|允许|否则|能否|是否|可以吗|"
                     r"\b(if|until|don't|not|never|no|unless|wait|skip|except|stop)\b", re.I)


def text_form(text):
    require(type(text) is str and 0 < len(text) <= 384 and text.isprintable(), "induction_text")
    return text.strip().removesuffix("。").replace("，", ",")


def _scope(text):
    # A damaged optional pack must not disrupt unrelated ordinary language or queries.
    return ("异常" in text and "电" in text and "汇报" in text and text.count(",") == 3
            and not _UNSAFE.search(text))


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf8")


def canonical(labels):
    order = "检查所有「" + "」和「".join(labels) + "」，异常时复核，低电回桩续办，最后返回汇报。"
    require(parse(order) == list(labels), "induction_labels")
    return order


def validate(snapshot):
    require(type(snapshot) is dict and set(snapshot) == {"schema", "catalog", "patterns", "sources", "receipts"}
            and snapshot["schema"] == VERSION, "induction_schema")
    names = snapshot["catalog"]
    require(type(names) is list and 1 <= len(names) <= 256 and all(
        type(n) is str and re.fullmatch(r"[\w-]{1,32}", n)
        and not _UNSAFE.search(n) and not any(d in n for d in SPLITTERS)
        for n in names) and names == sorted(set(names)), "induction_catalog")
    patterns = snapshot["patterns"]
    require(type(patterns) is list and 1 <= len(patterns) <= 64, "induction_size")
    for p in patterns:
        require(type(p) is list and len(p) == 3 and all(type(v) is str for v in p), "induction_pattern")
        left, sep, right = p
        require(1 <= len(left) <= 80 and 1 <= len(right) <= 160 and sep in SPLITTERS
                and left.isprintable() and right.isprintable()
                and _scope(left + right), "induction_scope")
    require(patterns == [list(p) for p in sorted({tuple(p) for p in patterns})], "induction_conflict")
    sources = snapshot["sources"]
    require(type(sources) is list and 2 * len(patterns) <= len(sources) <= 512
            and all(type(x) is str and re.fullmatch("[a-f0-9]{64}", x) for x in sources)
            and sources == sorted(set(sources)), "induction_sources")
    require(type(snapshot["receipts"]) is str and re.fullmatch("[a-f0-9]{64}", snapshot["receipts"]), "induction_receipts")
    require(len(encode(snapshot)) <= LIMIT, "induction_too_large")


def propose(value, snapshot):
    """Decide one whole utterance. Never return multiple competing parses."""
    validate(snapshot)
    text = text_form(value)
    if not _scope(text):
        return None
    try:
        parse(value)
    except ValueError:
        pass
    else:
        return None
    candidates = []
    for prefix, sep, suffix in snapshot["patterns"]:
        if text.startswith(prefix) and text.endswith(suffix):
            labels = text[len(prefix):-len(suffix)].split(sep)
            if (1 <= len(labels) <= 8 and len(labels) == len(set(labels))
                    and all(n in snapshot["catalog"] for n in labels)):
                candidates.append(canonical(labels))
    return candidates[0] if len(candidates) == 1 else None


def resolve(text, path, expected_digest):
    """Disk identity is not authorization. Callers supply the path and digest from site policy."""
    if type(text) is not str or not text.isprintable() or not _scope(text.replace("，", ",")):
        return None
    require(type(expected_digest) is str and re.fullmatch("[a-f0-9]{64}", expected_digest),
            "induction_pin")
    try:
        source = Path(path)
        require(source.is_file() and not source.is_symlink(), "induction_unavailable")
        with source.open("rb") as file:
            raw = file.read(LIMIT + 1)
        require(len(raw) <= LIMIT and sha256(raw).hexdigest() == expected_digest, "induction_pin")
        data = json.loads(raw)
        require(raw == encode(data), "induction_encoding")
    except (TypeError, OSError, RecursionError) as exc:
        raise ValueError("induction_unavailable") from exc
    return propose(text, data)
