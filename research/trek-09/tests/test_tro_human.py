"""SDD-177 AC-1..4. No network access, external corpus, ROS or inference needed."""
from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from agent import planning
from edge_contracts.descriptor import binding
from edge_contracts.errors import Refused
from plugins.skill_packs.english_navigation import profile
from plugins.skill_packs.english_navigation.routes import RouteIndex
from tests.system.tro_human import routes, sources, study, versions, walk


class HumanCommands(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.catalog = self.temp / "sites"
        self.pin = profile.build(self.catalog, ("kitchen", "garage", "living room"))
        self.caps = study.tools()

    def test_reference_uses_full_span_and_unique_entity(self):
        root = ET.fromstring("""
          <huricExample><commands><command><tokens>
            <token id="1" surface="to"/><token id="2" surface="the"/>
            <token id="3" surface="living"/><token id="4" surface="room"/>
          </tokens><semantics><frames><frame name="Motion"><frameElements>
            <frameElement type="Goal" semanticHead="4"><token id="1"/><token id="2"/>
            <token id="3"/><token id="4"/></frameElement>
          </frameElements></frame></frames></semantics></command></commands>
          <semanticMap><entities><entity><attributes><attribute name="lexical_references">
          <value>living room</value></attribute></attributes></entity></entities></semanticMap></huricExample>""")
        self.assertEqual(sources.reference(root), ("single", "living room"))
        entities = root.find("semanticMap/entities")
        entities.append(deepcopy(entities[0]))
        self.assertEqual(sources.reference(root), ("motion_unresolved", ""))
        ET.SubElement(root.find(".//frameElements"), "frameElement", type="Path")
        self.assertEqual(sources.reference(root), ("motion_roles", ""))

    def test_registration_and_installation(self):
        for names in [[], ["it"], ["office", "office"], ["kitchen or garage"], ["a.*b"], ["do not"]]:
            with self.subTest(names=names), self.assertRaises(ValueError):
                profile.catalogue(names)
        with self.assertRaises(FileExistsError):
            profile.build(self.catalog, ["office"])

    def test_raw_proposal_and_chinese_compatibility(self):
        with study.offline(self.catalog):
            provider, steps = profile.propose("Please walk to the living room.", self.caps, self.pin)
            self.assertEqual(provider, "skill/semantic_navigation@2.0.1")
            self.assertEqual(steps[0]["args"], {"place": "living room"})
            self.assertEqual(steps[0]["skill"]["digest"], self.pin)
            self.assertNotIn("operation_id", steps[0])
            current = study.call("前往北门", self.caps)
        with study.offline(profile.BASE):
            original = study.call("前往北门", self.caps)
        self.assertEqual(current["value"], original["value"])
        self.assertEqual(current["tools"], [study.NAV])

    def test_no_model_for_ambiguity_negation_and_compounds(self):
        with study.offline(self.catalog):
            for text in ["go to the kitchen or garage", "go to it", "go to the kitchen?",
                         "go to the kitchen and then the garage", "do not go to the kitchen",
                         "if the lift is clear go to the garage", "go to the kitchen tomorrow",
                         "go to the library", "go to the kitchen\nbut do not enter", "go to the kitchen" + " "*170]:
                with self.subTest(text=text), self.assertRaises(Refused):
                    profile.propose(text, self.caps, self.pin)
            planning.model_proposal.assert_not_called()
            planning.http_json.assert_not_called()

    def test_wrong_snapshot_or_missing_dependency(self):
        with study.offline(self.catalog):
            with self.assertRaises(Refused):
                profile.propose("go to the kitchen", self.caps, "0"*64)
            with self.assertRaises(Refused):
                profile.propose("go to the kitchen", {}, self.pin)
        with study.offline(self.temp / "absent"):
            with self.assertRaises(Refused):
                profile.propose("go to the kitchen", self.caps, self.pin)

    def test_guard_rejects_unready_or_repurposed_tools_before_planning(self):
        cases = [
            {"draining": True}, {"draining": "false"}, {"status": "draining"}, {"status": "offline"},
            {"status": "unavailable"}, {"status": "blocked"}, {"ready": False}, {"available": False},
            {"health": "unhealthy"}, {"lifecycle": "draining"}, {"availability": "unavailable"},
            {"id": "status"}, {"parameters": {}}, {"effect": "read"}, {"outcomes": {}},
            {"version": "6.2.4"}, {"version": ""}, {"endpoint": "http://127.0.0.1:8140/navigate"},
            {"_soft": {"binding": profile.DEFAULT_TOOL_BINDING}},
            {"_physical": {"binding": profile.DEFAULT_TOOL_BINDING}},
        ]
        with study.offline(self.catalog), patch.object(planning, "plan") as plan:
            for mutation in cases:
                caps = deepcopy(self.caps)
                caps[study.NAV].update(mutation)
                with self.subTest(mutation=mutation), self.assertRaises(Refused):
                    profile.propose("go to the kitchen", caps, self.pin)
            plan.assert_not_called()
            planning.model_proposal.assert_not_called()
            planning.http_json.assert_not_called()

    def test_guard_detects_change_inside_planner_and_preserves_unrelated_tool(self):
        for mutation in ({"status": "offline"}, {"draining": True}, {"version": "7.0.0"},
                         {"endpoint": "http://127.0.0.1:8123/navigate"}):
            caps = deepcopy(self.caps)

            def on_event(*unused):
                caps[study.NAV].update(mutation)

            with self.subTest(mutation=mutation), study.offline(self.catalog):
                with self.assertRaises(Refused):
                    profile.propose("go to the kitchen", caps, self.pin, trace=on_event)
                planning.model_proposal.assert_not_called()
                planning.http_json.assert_not_called()
        self.caps["survey_area"]["draining"] = True
        original = deepcopy(self.caps)
        with study.offline(self.catalog):
            _, steps = profile.propose("go to the kitchen", self.caps, self.pin)
        self.assertEqual(steps[0]["binding"], profile.DEFAULT_TOOL_BINDING)
        self.assertEqual(self.caps, original)

    def test_explicit_replacement_pin_requires_compatible_contract(self):
        cap = self.caps[study.NAV]
        cap.update(status="ready", version="6.2.4", endpoint="http://127.0.0.1:8140/nav")
        with study.offline(self.catalog):
            provider, steps = profile.propose("go to the kitchen", self.caps, self.pin,
                                              expected_binding=binding(cap))
            self.assertEqual(provider, "skill/semantic_navigation@2.0.1")
            self.assertEqual(steps[0]["binding"], binding(cap))
            for change in ({"effect": "read"}, {"id": "different"}, {"endpoint": "missing"}):
                invalid = {**self.caps, study.NAV: {**cap, **change}}
                with self.subTest(change=change), self.assertRaises(Refused):
                    profile.propose("go to the kitchen", invalid, self.pin,
                                    expected_binding=binding(invalid[study.NAV]))

    def test_guard_ignores_neither_changed_goal_nor_old_snapshot(self):
        with study.offline(self.catalog):
            output = profile.propose("go to the kitchen", self.caps, self.pin)
            output[1][0]["args"]["place"] = "garage"
            with patch.object(planning, "plan", return_value=output), self.assertRaises(Refused):
                profile.propose("go to the kitchen", self.caps, self.pin)
        path = self.catalog / profile.NAME
        nav = json.loads(path.read_bytes())
        nav["version"] = "2.0.0"
        path.write_text(json.dumps(nav), encoding="utf-8")
        with study.offline(self.catalog), self.assertRaises(Refused):
            profile.propose("go to the kitchen", self.caps, self.pin)

    def test_all_historical_decisions_and_guarded_rerun_match(self):
        comparison = versions.review()
        self.assertEqual(comparison["rows"], 5315)
        self.assertEqual(comparison["changed_decisions"], 0)
        self.assertGreater(comparison["replaced_skill_identities"], 0)

    def test_snapshot_replaced_before_agent_binding(self):
        other = self.temp / "replacement"
        profile.build(other, ["kitchen"])
        old_plan = planning.plan

        def changed(*args, **kwargs):
            with study.offline(other):
                return old_plan(*args, **kwargs)

        with study.offline(self.catalog), patch.object(planning, "plan", side_effect=changed):
            with self.assertRaises(Refused):
                profile.propose("go to the kitchen", self.caps, self.pin)

    def test_unchanged_non_english_patterns(self):
        previous = json.loads((profile.BASE / profile.NAME).read_bytes())
        revised = json.loads((self.catalog / profile.NAME).read_bytes())
        self.assertEqual([r for r in previous["patterns"] if r["rule"] != "nav.english_place"],
                         [r for r in revised["patterns"] if r["rule"] != profile.RULE])
        self.assertEqual(previous["compound_block_pattern"], revised["compound_block_pattern"])

    def test_original_archive_and_distinct_denominators(self):
        report = study.review()
        self.assertEqual(report["groups"]["Robocup"]["n"], 167)
        self.assertEqual(report["groups"]["Robocup"]["categories"]["single"], 13)
        self.assertEqual(report["groups"]["rxr"]["n"], 4551)
        self.assertEqual(report["groups"]["synthetic"]["methods"]["strict"]["refused"], 76)
        self.assertEqual(report["groups"]["synthetic"]["methods"]["strict"]["exact"], 32)

    def test_missing_record_unsupported_binding_and_mismatched_inputs(self):
        doc = json.loads(gzip.decompress((study.EVIDENCE / "records.json.gz").read_bytes()))
        row = doc["rows"].pop()
        with self.assertRaisesRegex(ValueError, "cohort"):
            study.validate(doc)
        doc["rows"].append(row)
        hit = next(r for r in doc["rows"] if r["strict"]["outcome"] == "proposal")
        hit["strict"]["skill_digest"] = "unapproved"
        with self.assertRaisesRegex(ValueError, "not bound"):
            study.validate(doc)
        path = self.temp / "wrong.zip"
        path.write_bytes(b"bad input")
        with self.assertRaisesRegex(ValueError, "checksum"):
            sources.huric(path)


class HumanRoutes(unittest.TestCase):
    def test_distinct_order_with_same_words_and_endpoints(self):
        a = (0, 1, 2, 3)
        b = (0, 3)
        first = "red door then blue desk then green tree"
        second = "green tree then blue desk then red door"
        index = RouteIndex([(a, first), (b, second)])
        commands = index.propose(0, first)
        self.assertEqual(commands["ordered"], a)
        self.assertEqual(index.propose(0, second)["ordered"], b)
        self.assertEqual(commands["goal"], b)
        self.assertEqual(routes.prefix(a, b), 0)
        self.assertEqual(routes.prefix(a, a), 3)
        with self.assertRaisesRegex(ValueError, "unknown"):
            index.propose(1, first)
        with self.assertRaisesRegex(ValueError, "unique"):
            RouteIndex([(a, first), (a, second)])

    def test_dropped_confirmation_query_and_blocked_edge(self):
        edges = {(8, 9), (9, 7)}
        result = walk.walk("task", 8, (8, 9, 7), edges, "map")
        self.assertEqual(result, dict(route=[8, 9, 7], checked=True, dispatched=2, sealed=2,
                                      state="SUCCEEDED", queried=["task/leg/9"]))
        blocked = walk.walk("reverse", 7, (7, 9, 8), edges, "map")
        self.assertEqual(blocked["state"], "HUMAN_INTERVENTION_REQUIRED")
        self.assertEqual(blocked["route"], [7])
        self.assertFalse(blocked["checked"])

    def test_wrong_confirmation_cannot_seal(self):
        with patch.object(walk.DiscreteSite, "query_operation", return_value={"found": False}):
            result = walk.walk("lost", 8, (8, 9, 7), {(8, 9), (9, 7)}, "map")
        self.assertFalse(result["checked"])
        self.assertEqual(result["route"], [8, 9])
        self.assertEqual(result["sealed"], 0)

    def test_action_evidence_and_rejection(self):
        doc = json.loads(gzip.decompress((routes.EVIDENCE / "routes.json.gz").read_bytes()))
        report = routes.review()
        self.assertEqual(report["strata"]["all"]["n"], 3034)
        self.assertEqual(report["source"]["overlap"], 0)
        doc["rows"][0]["ordered"]["queried"] = ["another/leg/0"]
        with self.assertRaisesRegex(ValueError, "operation mismatch"):
            routes.summarize(doc)
        doc["rows"].pop()
        with self.assertRaisesRegex(ValueError, "missing query"):
            routes.summarize(doc)

    def test_reader_fix_keeps_original_experiment(self):
        first = json.loads((routes.LOCK.parent / "routes-lock.json").read_bytes())
        src = Path(routes.__file__).read_text(encoding="utf-8")
        original = (src.replace("tro-human/rechecked", "tro-human")
                    .replace("routes-lock-v2.json", "routes-lock.json")
                    .replace('json.loads(encode(result)) == expected["results"]',
                             'encode(result) == encode(expected["results"])'))
        previous = routes.signature()
        previous["source"]["tests/system/tro_human/routes.py"] = sha256(original.encode()).hexdigest()
        self.assertEqual(previous, first)
        current = json.loads(gzip.decompress((routes.EVIDENCE / "routes.json.gz").read_bytes()))
        old = json.loads(gzip.decompress((routes.EVIDENCE.parent / "routes.json.gz").read_bytes()))
        self.assertEqual(old.pop("protocol"), first)
        self.assertEqual(current.pop("protocol"), routes.signature())
        self.assertEqual(sha256(routes.encode(current)).digest(), sha256(routes.encode(old)).digest())


if __name__ == "__main__":
    unittest.main()
