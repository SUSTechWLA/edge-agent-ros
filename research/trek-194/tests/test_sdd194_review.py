"""Offline SDD-194 verifier regression. Archived calls and deliberately empty controls only."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge_contracts.mission_order import digest
from tests.system import sdd193_review as archive
from tests.system import sdd194_review as verifier


def empty_control(trial):
    """Counterexample for the denominator: taking no action can never complete a positive mission."""
    key, group, spec, _ = trial
    site, _ = verifier.study.world(*trial, False)
    return dict(key=key, group=group, spec=spec, text=spec["text"], known=verifier.semantics.known(spec["text"]),
                initial=digest(site.view()), goals=None, choice=None, calls=[], llm_calls=0, elapsed_ms=1,
                events=["accepted", "blocked"], state="BLOCKED", steps=[], effects=[], audit=site.audit(),
                receipt_sha256=digest({}))


class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trials = verifier.study.trials()
        # SDD-193 has the same local profile as A. Add only its implicit routing metadata in memory.
        cls.old = archive.load()["llamacpp"]["rows"]
        for row in cls.old:
            for call in row["calls"]:
                call.update(route="local", decision="station_profile")
        cls.rows = cls.old + [empty_control(t) for t in cls.trials[54:]]

    def test_offline_replay_preserves_original_and_extra_denominators(self):
        with patch("socket.socket.connect", side_effect=AssertionError("network access")):
            scores = verifier.review(self.rows, "A")
        original, extra = scores["original"], scores["extra"]
        self.assertEqual((original["positive"], original["accepted"], original["negative"], original["stopped"]),
                         (50, 33, 4, 4))
        self.assertEqual((original["calls"], original["effects"], original["local_calls"]), (52, 965, 52))
        self.assertEqual((extra["positive"], extra["accepted"], extra["negative"], extra["stopped"]),
                         (10, 0, 6, 6))
        self.assertEqual((extra["checked_stop"], extra["pairs"], extra["both"], extra["zero_calls"]),
                         (0, 5, 0, 16))
        self.assertEqual(scores["groups"]["extra-hold"]["stopped"], 3)
        self.assertEqual(sum(v["n"] for v in scores["groups"].values()), 70)

    def test_matrix_rejects_omissions_duplicates_order_and_unknown_arms(self):
        for changed in (self.rows[:-1], [self.rows[1], *self.rows[1:]], self.rows[::-1]):
            with self.assertRaisesRegex(ValueError, "matrix"):
                verifier.review(changed, "A")
        with self.assertRaisesRegex(ValueError, "arm"):
            verifier.review(self.rows, "probe")

    def test_file_inventory_and_ambiguous_json(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rows"
            path.mkdir()
            for row in self.rows:
                (path / (row["key"] + ".json")).write_text(json.dumps(row), encoding="utf8")
            self.assertEqual(verifier.read_rows(folder), self.rows)
            orphan = path / "unlisted.json"
            orphan.write_text("{}", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "files"):
                verifier.read_rows(folder)
            orphan.unlink()
            first = path / (self.rows[0]["key"] + ".json")
            first.write_text('{"state":"BLOCKED","state":"SUCCEEDED"}', encoding="utf8")
            with self.assertRaises(ValueError):
                verifier.read_rows(folder)

    def test_station_score_and_receipt_tampering(self):
        for field in ("operation", "command", "energy", "score", "goal", "report", "edits", "checks", "dispatch"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                row = deepcopy(self.rows[0])
                if field == "operation":
                    row["steps"][0]["operation"] = "other"
                elif field == "command":
                    row["effects"][1]["command"]["operation_id"] = row["effects"][0]["command"]["operation_id"]
                elif field == "energy":
                    row["effects"][0]["energy"] += 1
                elif field == "score":
                    row["audit"]["duplicate_effects"] += 1
                elif field == "goal":
                    row["goals"].reverse()
                elif field == "report":
                    row["receipt_sha256"] = digest({})
                elif field == "edits":
                    row["edits"].append("unauthorized")
                elif field == "checks":
                    row["steps"][0]["checks"] = []
                else:
                    row["events"].append("dispatch")
                verifier.check_row(row, self.trials[0], "A")

    def test_model_calls_replay_original_inputs_roles_and_effects(self):
        index = next(i for i, r in enumerate(self.old) if r["choice"])
        for field in ("input_sha256", "output_sha256", "revision", "role", "decision", "route", "proposal",
                      "context", "choice", "reused_call"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                row = deepcopy(self.old[index])
                call = row["calls"][-1]
                seen = set()
                if field == "proposal":
                    call["proposal"]["findings"][0]["evidence"] = "X"
                    call["output_sha256"] = digest(call["proposal"])
                elif field == "context":
                    call["context"].pop("operation_id")
                elif field == "choice":
                    row["choice"]["destination"] = "elsewhere"
                elif field == "reused_call":
                    seen.add(call["context"]["call_id"])
                else:
                    call[field] = "wrong"
                verifier.check_row(row, self.trials[index], "A", seen)

    def test_hybrid_and_offline_policies_differ_only_on_review(self):
        roles = verifier.initiative
        for arm in ("A", "C", "B", "D"):
            route = "cloud" if arm in ("B", "D") else "local"
            self.assertEqual(verifier._route(arm, roles.PLAN), (route, "station_profile"))
        for role in (roles.PLAN, roles.RESOLVE):
            for arm in ("E", "F"):
                self.assertEqual(verifier._route(arm, role), ("local", "local_first"))
        for role in (roles.REVIEW, roles.RECHECK):
            self.assertEqual(verifier._route("E", role), ("cloud", "review_conflict"))
            self.assertEqual(verifier._route("F", role), ("local", "offline_before_send"))


if __name__ == "__main__":
    unittest.main()
