"""SDD-177 AC-8. Compare the archived c03ac8b decisions with the guarded site entry."""
import gzip
from hashlib import sha256
import json

from . import study
from .sources import require


def compare(rows, new_rows, old_pin, new_pin):
    require(len(rows) == len(new_rows) == 5315 and old_pin != new_pin, "version inventory")
    replacements = 0
    for first, second in zip(rows, new_rows):
        expected = first.copy()
        for arm in ("skill", "strict"):
            attempt = first[arm]
            if attempt.get("provider") == "skill/semantic_navigation@2.0.0":
                require(attempt.get("skill_digest") == old_pin, "unknown historical binding")
                expected[arm] = dict(attempt, provider="skill/semantic_navigation@2.0.1", skill_digest=new_pin)
                replacements += 1
        require(expected == second, "changed paired decision")
    require(replacements > 0, "missing version transition")
    return replacements


def review():
    here = study.HERE
    src = study.EVIDENCE.parent
    raw = (src / "records.json.gz").read_bytes()
    original = json.loads(gzip.decompress(raw))
    published = json.loads((src / "summary.json").read_bytes())
    lock = (here / "lock.json").read_bytes().replace(b"\r\n", b"\n")
    require(sha256(lock).hexdigest() == "264e29d95f2246b5fdee8e11861c840f954d48d713c98a3fdc14fbf9a73e751b"
            and original["plan"] == json.loads(lock), "historical lock")
    require(sha256(raw).hexdigest() == published["archive_sha256"] ==
            "fe7232b7f0feb2354d39aa41d919f58f94420fbf615c5ee1673cb61d37a69faf", "historical archive")
    require(sha256(study.encode(original)).hexdigest() == published["results"]["digest"],
            "historical document")
    # Resolve each historical hash from retained bytes, never from a manifest entry alone.
    for rel, digest in original["plan"]["source"].items():
        path = study.ROOT / rel
        if rel in ("plugins/skill_packs/english_navigation/profile.py", "tests/system/tro_human/study.py"):
            path = here / "original" / (path.name + ".txt")
        require(sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == digest, "old source: " + rel)
    updated = study.review()
    current = json.loads(gzip.decompress((study.EVIDENCE / "records.json.gz").read_bytes()))
    require(original["plan"]["inputs"] == current["plan"]["inputs"]
            and original["plan"]["choices"] == current["plan"]["choices"]
            and published["results"]["groups"] == updated["groups"]
            and original["rxr"] == current["rxr"] and original["alias_count"] == current["alias_count"],
            "cohort or metric drift")
    swaps = compare(original["rows"], current["rows"], original["profile"], current["profile"])
    return dict(rows=len(current["rows"]), replaced_skill_identities=swaps, changed_decisions=0)


if __name__ == "__main__":
    print(json.dumps(review(), sort_keys=True))
