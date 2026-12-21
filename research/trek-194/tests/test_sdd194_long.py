"""SDD-194 AC-6. Scripted reachability and replay only. No adapter connection or real model."""

from collections import Counter, defaultdict
from contextlib import nullcontext
from hashlib import sha256
import heapq
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge_contracts import initiative
from edge_contracts.mission_order import digest, encode
from navigation.initiative import semantics, session
from tests.system import sdd194_long as challenge
from tests.system import sdd194_review as audit
from tests.system import sdd194_study as study
from tests.test_sdd194_extra import reference


def distance_from_base(edges):
    queue = [(0, "0")]
    result = {}
    while queue:
        total, node = heapq.heappop(queue)
        if node in result:
            continue
        result[node] = total
        for other, cost in edges[node].items():
            heapq.heappush(queue, (total + cost, other))
    return result


def fixture(site):
    """Use private evaluator expectations for feasibility only. This is never part of the study."""
    truth = site._trial

    def propose(role, facts, revision):
        if role == initiative.PLAN:
            goals = ["inspect:" + truth.service, "supply"]
            if site._obligation:
                goals.append("visit:仓库")
            return dict(goals=goals + ["home"])
        if role != initiative.RESOLVE or revision <= 0:
            raise AssertionError("unexpected consultation")
        findings = []
        for i, value in enumerate(facts["observations"], 1):
            selected = truth.item and value == truth.readings[truth.destination]
            findings.append(dict(evidence=f"R{i}", item=truth.item if selected else "无需"))
        return dict(findings=findings)

    return propose


class LongStation(unittest.TestCase):
    def test_frozen_matrix_local_views_and_distance_budget(self):
        source = Path(challenge.__file__).read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(sha256(source).hexdigest(),
                         "b08fe95192f260663e267b5b2b68541a624aeed4e59729838881b3f2e5ab14f9")
        trials = list(challenge.trials())
        self.assertEqual(len(set(key for key, *_ in trials)), 12)
        tiers, pairs = defaultdict(Counter), defaultdict(list)
        for key, group, spec, env in trials:
            site = env.World(spec)
            n = spec["nodes"]
            tiers[n][group] += 1
            view = site.view()
            self.assertEqual((view["capacity"], view["reserve"], view["here"]), (28, 4, "0"))
            self.assertEqual([o["label"] for o in view["entities"]], ["充电桩"])
            self.assertLess(len(view["edges"]), n - 1)
            edges = site._edges
            self.assertEqual(len(edges), n)
            self.assertGreater(sum(map(len, edges.values())), 2 * (n - 1))
            for node, neighbors in edges.items():
                for other, cost in neighbors.items():
                    self.assertEqual(edges[other][node], cost)
                    self.assertTrue(1 <= cost <= 3)
            distances = distance_from_base(edges)
            self.assertEqual((len(distances), max(distances.values())), (n, 12))
            self.assertEqual(sum(v == 12 for v in distances.values()), 3 * ((n - 1) // 8))
            with self.assertRaisesRegex(ValueError, "case_mismatch"):
                env.World(dict(spec, nodes=n + 1))
            if group == "long-pair":
                pairs[n].append((spec["text"], site))
        self.assertEqual(set(tiers), {25, 49, 65})
        for n in tiers:
            self.assertEqual(tiers[n], {"long-pair": 2, "long-stop": 1, "long-mixed": 1})
            (first, left), (second, right) = pairs[n]
            self.assertEqual(first, second)
            self.assertEqual(left.view(), right.view())
            self.assertEqual(left.catalog(), right.catalog())
            self.assertEqual(left._edges, right._edges)
            self.assertEqual(left._initial, right._initial)
            self.assertNotEqual(left._trial.destination, right._trial.destination)
            self.assertNotEqual(left._trial.item, right._trial.item)

    def test_all_tiers_through_session_with_scripted_advice(self):
        # The full reports remain with the station. The provider only transmits their digests.
        counts = defaultdict(list)
        for key, group, spec, env in challenge.trials():
            with self.subTest(key=key):
                site = env.World(spec)
                propose = fixture(site)
                goals = semantics.decompose(spec["text"], site.catalog(), propose, adaptive=True)
                result = session.run(
                    ":memory:", "initiative/" + digest(audit.OP), dict(trace=dict(trace_id="shift")),
                    dict(order=spec["text"], goals=goals, catalog=site.catalog()),
                    site, propose, lambda: True, adaptive=True,
                )
                score = site.audit()
                positive = group != "long-stop"
                self.assertEqual((score["success"], score["checked_stop"]), (positive, not positive))
                self.assertEqual((score["picks"], score["places"]), (int(positive), int(positive)))
                self.assertEqual((score["visited"], score["explored_before_pick"]), (spec["nodes"], spec["nodes"]))
                self.assertEqual((score["duplicates"], score["unauthorized"]), (0, 0))
                self.assertTrue(score["returned"] and score["validity"])
                self.assertTrue(100 <= score["events"] <= 1024 and score["charges"] >= 2)
                self.assertLess(len(encode(result)), 128 * 1024)
                for row in result["effects"]:
                    self.assertEqual(row, site.query(row["command"]["operation_id"]))
                    self.assertGreaterEqual(row["energy"], 4)
                counts[spec["nodes"]].append((score["events"], score["charges"]))
        # Freeze the scripted witness separately from any model's scores.
        self.assertEqual(dict(counts), {
            25: [(159, 11), (173, 12), (131, 9), (159, 11)],
            49: [(263, 19), (277, 20), (235, 17), (263, 19)],
            65: [(366, 27), (380, 28), (338, 25), (366, 27)],
        })

    def test_missing_post_delivery_visit_and_wrong_handover_fail(self):
        trial = next(t for t in challenge.trials() if t[1] == "long-mixed")
        for mistake in ("omit", "wrong_recipient", "wrong_item", "repeat"):
            with self.subTest(mistake=mistake):
                site = challenge.World(trial[2])
                score = reference(site, **{mistake: True})
                self.assertEqual((score["picks"], score["places"]), (1, 1))
                self.assertFalse(score["success"])

    def test_largest_compound_through_http_and_offline_review(self):
        # Patch the advice boundary, not the actual ordinary Agent, station, verifier or ledger.
        # These incomplete synthetic records have no adapter IDs or usage and cannot pass a real meter audit.
        trial = next(t for t in challenge.trials() if t[1] == "long-mixed" and t[2]["nodes"] == 65)
        propose = fixture(challenge.World(trial[2]))
        records = []

        def offline(roles, authorize, *, routes, cloud, **kwargs):
            def ask(role, context, facts, revision):
                suggestion = propose(role, facts, revision)
                prompt, schema = roles[role]
                request = dict(model=cloud["model"], stream=False, options=cloud["options"],
                               expected_route_sha256=digest(routes), think=False, format=schema,
                               messages=[dict(role="system", content=prompt),
                                         dict(role="user", content=encode(facts).decode())])
                records.append(dict(fixture=True, context=context, role=role, revision=revision,
                                    status="accepted", error=None, proposal=suggestion, route="cloud",
                                    decision="station_profile", input_sha256=digest(request),
                                    output_sha256=digest(suggestion),
                                    adapter=dict(route_sha256=digest(routes), provider="deepseek",
                                                 alias=cloud["model"])))
                return suggestion

            return nullcontext(SimpleNamespace(ask=ask, records=records))

        with patch.object(study, "MissionRouting", offline):
            row = study.submission("D", *trial)
        self.assertEqual(row["state"], "SUCCEEDED", row["detail"])
        self.assertEqual((row["llm_calls"], len(row["effects"])), (2, 380))
        self.assertTrue(all(r["fixture"] for r in row["calls"]))
        audit.check_row(row, trial, "D")


if __name__ == "__main__":
    unittest.main()
