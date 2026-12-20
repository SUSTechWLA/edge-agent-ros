"""SDD-165. Check the original local journal and offline component witnesses."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from tests.system.tro_rua.__main__ import inspect_row, review, verify_upstream
from tests.system.tro_rua.component import read, replay_probe

EVIDENCE = Path(__file__).resolve().parents[1] / "docs/evidence/tro-rua"


class ComponentWitnesses(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        source = EVIDENCE / "records-001.zip"
        self.assertEqual(sha256(source.read_bytes()).hexdigest(),
                         "1f6c86bba43a56d1c0f304c74fdf4ae599fd779779eccb96adce5f9b81c0c151")
        with zipfile.ZipFile(source) as bundle:
            self.assertEqual(len(bundle.namelist()), 49)
            for name in bundle.namelist():
                self.assertEqual(name, Path(name).name)
                self.assertTrue(name.endswith(".json"))
                (self.folder / name).write_bytes(bundle.read(name))

    def test_recompute_every_witness(self):
        report = review(self.folder)
        self.assertEqual(report, read(EVIDENCE / "report-001.json"))
        self.assertEqual(len(report["rows"]), 45)
        self.assertEqual(sum(r["effect"] for r in report["rows"]), 36)
        self.assertEqual(report["queue"]["calls"], ["base", "west"])

    def test_identity_and_index_change_retrieval_only(self):
        report = review(self.folder)
        for mode, expected in {"handle": [0, 1, 2], "arguments": [0, 2, 2],
                               "index": [2, 2, 2]}.items():
            with self.subTest(mode=mode):
                rows = [r for r in report["rows"] if r["mode"] == mode]
                self.assertEqual([sum(r["confirmed"] for r in rows if r["method"] == method
                                      and r["case"] in {"lost", "saved"})
                                  for method in ("ura", "phy", "trek")], expected)
                self.assertFalse(any(r["confirmed"] for r in rows if r["case"] in {"unknown", "offline"}))
        self.assertEqual(read(self.folder / "phy-lost-arguments.json")["result"]["status"], "unknown")

    def test_live_original_reply_without_external_sources(self):
        with tempfile.TemporaryDirectory() as work:
            replay = replay_probe(Path(work))
        self.assertEqual(replay, read(self.folder / "replay.json"))

    def test_omission_or_modified_evidence_rejected(self):
        file = self.folder / "trek-live-index.json"
        file.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "digest"):
            review(self.folder)
        file.unlink()
        with self.assertRaisesRegex(ValueError, "inventory"):
            review(self.folder)

    def test_unverified_dependency_or_version_rejected(self):
        with self.assertRaisesRegex(ValueError, "dependencies"):
            verify_upstream(self.folder)
        file = self.folder / "manifest.json"
        manifest = read(file)
        manifest["upstream"]["phy"]["commit"] = "unexpected"
        file.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "version"):
            review(self.folder)

    def test_raw_effects_and_receipts_independently_checked(self):
        file = self.folder / "trek-lost-index.json"
        row = read(file)
        row["events"].insert(2, row["events"][1])
        with self.assertRaisesRegex(ValueError, "event_count_or_order"):
            inspect_row(row)
        row = read(file)
        row["result"]["receipt"]["invocation_id"] = "other"
        with self.assertRaisesRegex(ValueError, "receipt"):
            inspect_row(row)
        row = read(self.folder / "phy-offline-index.json")
        row["events"][-1]["receipt"] = {"phase": "succeeded"}
        with self.assertRaisesRegex(ValueError, "query"):
            inspect_row(row)


if __name__ == "__main__":
    unittest.main()
