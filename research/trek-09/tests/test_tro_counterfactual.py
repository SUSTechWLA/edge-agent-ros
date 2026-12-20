"""SDD-173 AC-5 paired archive, image, and receipt checks."""
from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
import unittest

from tests.system.tro_rgb.counterfactual import baseline, pair, summarize
from tests.system.tro_rgb.camera import layout

DATA = Path(__file__).resolve().parents[1] / "docs/evidence/tro-rgb"


class PostRemoval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.control, cls.identity = baseline(DATA)
        cls.raw = (DATA / "counterfactual.json.gz").read_bytes()
        cls.rows = json.loads(gzip.decompress(cls.raw))
        cls.saved = json.loads((DATA / "counterfactual.json").read_bytes())

    def test_replay_and_losses(self):
        counts = summarize(self.control, self.rows)
        self.assertEqual(dict(**self.identity, sha256=sha256(self.raw).hexdigest(),
                              counts=counts), self.saved)
        self.assertEqual([c["n"] for c in counts.values()], [64]*5)
        self.assertEqual([c["delivered"] for c in counts.values()], [64, 64, 63, 51, 28])
        self.assertEqual(counts["138"]["lost"], [173152])
        self.assertEqual(counts["207"]["lost"], [173144])
        self.assertEqual(len(counts["276"]["still_failed"]), 36)

    def test_missing_or_swapped_order(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            summarize(self.control, self.rows[:-1])
        with self.assertRaisesRegex(ValueError, "wrong_pair"):
            pair(self.control[0], self.rows[1])

    def test_unmodified_pixels_and_unrelated_nodes(self):
        node = layout(self.rows[0]["order"]["seed"])[1]
        for key, shot in [(node, 0), ("0", 2)]:
            changed = deepcopy(self.rows[0])
            changed["images"][key][shot][0] = "0"*64
            with self.assertRaisesRegex(ValueError, "other_frames"):
                pair(self.control[0], changed)
        changed = deepcopy(self.rows[0])
        changed["images"][node][2][0] = self.control[0]["images"][node][2][0]
        with self.assertRaisesRegex(ValueError, "same_pixels"):
            pair(self.control[0], changed)

    def test_wrong_receipt(self):
        changed = deepcopy(self.rows[0])
        changed["order"]["receipts"][0]["energy"] += 1
        with self.assertRaisesRegex(ValueError, "witness"):
            pair(self.control[0], changed)
