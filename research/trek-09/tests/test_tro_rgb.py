"""SDD-173 standard-library review. Generating images needs the isolated extra dependencies."""
from copy import deepcopy
import gzip
import json
from pathlib import Path
import unittest

from navigation.open_floor.sign_reader import classify, combine
from tests.system.tro_rgb.study import score, sources
from tests.system.tro_rgb.sweep import optics

DATA = Path(__file__).resolve().parents[1] / "docs/evidence/tro-rgb"


class VisualEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bundle = json.loads(gzip.decompress((DATA/"records.json.gz").read_bytes()))
        cls.inputs = bundle["sources"]
        cls.open, cls.post, cls.covered = bundle["rows"][:3]

    def test_source_version(self):
        self.assertEqual(self.inputs, sources())

    def test_ambiguous_border(self):
        self.assertIsNone(classify([170, 155, 10]))
        self.assertIsNone(classify([4, 8, 52]))
        self.assertEqual(classify([17, 42, 172]), "red")
        with self.assertRaises(ValueError):
            classify([56, 99, 300])

    def test_same_stop_disagreement(self):
        for sample in [(1, "3", (9, "red")), (1, "3", (8, "green")),
                       (0, "3", None), (1, "2", None), (1, "3", (50, "red"))]:
            with self.assertRaises(ValueError):
                combine("3", [(0, "3", (8, "red")), sample])
        self.assertEqual(combine("3", [(0, "3", None), (2, "3", (8, "red"))]),
                         [{"node": "3", "id": "e8", "group": "red"}])

    def test_one_missing_entity(self):
        self.assertEqual(score(self.open["images"], self.open["orders"][-1])["delivered"], 1)
        for table in (self.post, self.covered):
            result = score(table["images"], table["orders"][-2])
            self.assertEqual((result["missed"], result["wrong_report"]), (1, 1))

    def test_tampering(self):
        source = self.open["orders"][-1]
        for field in ("query", "world", "amendment"):
            with self.assertRaises(ValueError):
                score(self.open["images"], dict(source, **{field: "other"}))
        modified = deepcopy(source)
        modified["receipts"][1]["command"]["operation_id"] = source["query"]
        with self.assertRaises(ValueError):
            score(self.open["images"], modified)
        with self.assertRaises(ValueError):
            score(self.covered["images"], source)

    def test_geometry(self):
        self.assertTrue(optics(173100, "2", 0, True)[-1]["overlap"])
        self.assertFalse(optics(173100, "2", 0, False)[-1]["overlap"])
        self.assertTrue(optics(173100, "2", 600, False)[-1]["outside"])
