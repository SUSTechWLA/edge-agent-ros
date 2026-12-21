"""SDD-183. Offline induction and independent site approval of bounded mission expressions."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from edge_contracts.live_mission import parse, require
from edge_contracts.mission_induction import (
    SPLITTERS, VERSION, encode, propose, resolve, text_form, validate,
)


def digest(value):
    """Digest of the exact JSON bytes installed by publish()."""
    return sha256(encode(value)).hexdigest()


def _pattern(text, labels):
    require(2 <= len(labels) <= 8, "need_paired_labels")
    choices = []
    for sep in SPLITTERS:
        block = sep.join(labels)
        if text.count(block) == 1:
            left, _, right = text.partition(block)
            choices.append((left, sep, right))
    require(len(choices) == 1, "unresolved_positions")
    return choices[0]


def _induce(examples, catalog):
    """Consume signed-off task exports, never direct requests. The owner authenticates the evidence."""
    require(type(examples) is list and 2 <= len(examples) <= 512, "sample_count")
    groups, sources, seen = {}, [], set()
    for sample in examples:
        require(type(sample) is dict and set(sample) == {"text", "order", "receipt"}, "sample")
        text = text_form(sample["text"])
        order = sample["order"]
        labels = parse(order)
        receipt = sample["receipt"]
        fields = ("task_id", "trace_id", "operation_id", "event_id")
        require(type(receipt) is dict and receipt.get("verdict") == "accepted"
                and receipt.get("statement") == digest([text, order]), "missing_witness")
        for k in fields:
            value = receipt.get(k)
            require(type(value) is str and 0 < len(value) <= 144 and value.isprintable()
                    and (k, value) not in seen, "evidence_reuse")
            seen.add((k, value))
        pat = _pattern(text, labels)
        sources.append(digest(text))
        groups.setdefault(pat, []).append(tuple(labels))
    # Avoid promoting a constant word into a slot when positions never varied.
    for tuples in groups.values():
        require(len(tuples) >= 2 and len(set.intersection(*(set(v) for v in tuples))) == 0,
                "insufficient_variation")
    require(len(groups) <= 64 and type(catalog) in (tuple, list) and len(catalog) <= 256
            and all(type(n) is str for n in catalog), "induction_capacity")
    candidate = dict(schema=VERSION, patterns=[list(p) for p in sorted(groups)],
                     catalog=sorted(catalog), sources=sorted(sources),
                     receipts=digest(sorted(digest(s["receipt"]) for s in examples)))
    validate(candidate)
    for sample in examples:
        require(propose(sample["text"], candidate) == sample["order"], "training_conflict")
    return candidate


def discover(export, witness_digest):
    """Join independently exported, undispatched language gaps to witnessed corrective tasks.

    The caller must authenticate the two site exports. No authority to read or alter an
    Agent ledger, issue a task, or install a candidate is acquired through this function.
    """
    raw = encode(export)
    require(len(raw) <= 2_097_152 and type(witness_digest) is str
            and sha256(raw).hexdigest() == witness_digest, "evidence_pin")
    evidence = json.loads(raw)
    require(type(evidence) is dict and set(evidence) == {"gaps", "corrections", "catalog"}, "site_export")
    gaps, corrections = evidence["gaps"], evidence["corrections"]
    require(type(gaps) is list and type(corrections) is list
            and 2 <= len(gaps) == len(corrections) <= 512, "missing_correction")
    blocked = {}
    for gap in gaps:
        require(type(gap) is dict and gap.get("reason") == "incomplete_mission"
                and type(gap.get("operations")) is list and not gap["operations"]
                and gap.get("state") == "BLOCKED", "not_semantic_gap")
        key = gap.get("event_id")
        require(type(key) is str and 1 <= len(key) <= 144 and key.isprintable()
                and key not in blocked, "gap_identity")
        blocked[key] = text_form(gap.get("text"))
    for sample in corrections:
        require(type(sample) is dict and type(sample.get("receipt")) is dict, "no_correction")
        receipt = sample["receipt"]
        source = receipt.get("corrects")
        require(type(source) is str and source in blocked and source != receipt.get("event_id")
                and blocked.pop(source) == text_form(sample.get("text")), "gap_mismatch")
    return _induce(corrections, evidence["catalog"])


def certify(export, witness_digest, challenges):
    """Independent site supplies acceptance and refusal controls, including retention cases."""
    candidate = discover(export, witness_digest)
    require(type(challenges) is list and 2 <= len(challenges) <= 2048, "challenge_count")
    seen = set(candidate["sources"])
    covered, refused = set(), 0
    for text, expected in challenges:
        form = text_form(text)
        key = digest(form)
        require(key not in seen, "holdout_leak")
        seen.add(key)
        require(propose(text, candidate) == expected, "failed_challenge")
        if expected is None:
            refused += 1
        else:
            for i, (prefix, sep, suffix) in enumerate(candidate["patterns"]):
                if form == prefix + sep.join(parse(expected)) + suffix:
                    covered.add(i)
    require(len(covered) == len(candidate["patterns"]) and refused > 0, "insufficient_coverage")
    return digest([VERSION, witness_digest, candidate, challenges])


def publish(path, export, witness_digest, challenges, approved):
    """Site policy pins approval over both the artifact AND its signed-off test cases."""
    # Snapshot before checking. Never install from a mutable object after verification.
    frozen, checks = json.loads(encode(export)), json.loads(encode(challenges))
    require(certify(frozen, witness_digest, checks) == approved, "approval_mismatch")
    raw = encode(discover(frozen, witness_digest))
    path = Path(path)
    with path.open("xb") as file:
        file.write(raw)
    return sha256(raw).hexdigest()


__all__ = ["VERSION", "certify", "discover", "digest", "publish", "resolve"]
