"""Tamper tests for the independent station replay. Run from a checkout on PYTHONPATH."""
import copy
import json
import unittest
from pathlib import Path
from review import review


class AuditTests(unittest.TestCase):
    raw = (Path(__file__).parent / "records.jsonl").read_bytes()
    rows = [json.loads(r) for r in raw.splitlines()]

    def test_complete(self):
        report = review(self.raw)
        self.assertEqual(report["n"], 12)
        self.assertEqual([p["effects"] for p in report["probes"]], [0, 1])

    def test_tamper(self):
        def detach(x):
            next(iter(x[1]["native"]["binding"].values()))["acknowledged"] = False

        for key, mutation in {
            "callback": detach,
            "tool": lambda x: x[1]["calls"][0]["tools"][0].update(id="unbound"),
            "receipt": lambda x: x[1]["receipts"][0].update(position="0"),
            "report": lambda x: x[2].update(report={"items": {}}),
            "prompt": lambda x: x[2].update(prompt=x[2]["prompt"]+"!"),
            "schema": lambda x: x[3]["calls"][0].update(names=["shell"]),
            "budget": lambda x: x[4]["calls"][0].update(max_tokens=8192),
            "missing": lambda x: x.pop(),
            "duplicate": lambda x: x.append(x[-1]),
        }.items():
            with self.subTest(key=key):
                broken = copy.deepcopy(self.rows)
                mutation(broken)
                with self.assertRaises(ValueError):
                    review(b"\n".join(json.dumps(r).encode() for r in broken))


if __name__ == "__main__":
    unittest.main()
