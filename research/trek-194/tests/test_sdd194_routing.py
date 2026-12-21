"""SDD-194 AC-3. Real model.consult + loopback Adapter with a sealed synthetic transport."""
from functools import partial
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from agent.mission_routing import MissionRouting
from edge_contracts.initiative import PLAN, REVIEW, RESOLVE, RECHECK
from tests.system.sdd194_adapter import routes, CLOUD, LOCAL
from tests.test_sdd189_advice import PROMPT, SCHEMA, FACTS


class Routing(TestCase):
    def setUp(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "model_provider"), *sys.path]):
            from model_provider import provider

        root = Path(self.enterContext(TemporaryDirectory()))
        self.config = root / "routes.json"
        self.config.write_text(json.dumps(routes("E")), encoding="utf-8")
        self.sent = []
        self.online = self.allowed = True
        self.after_send = lambda: None
        journal = provider.ModuleJournal(root / "journal.sqlite")
        self.addCleanup(journal.close)
        adapter = provider.Adapter(root, journal)
        adapter.invoke = partial(adapter.invoke, transport=self.transport)
        server = self.enterContext(provider.Server(("127.0.0.1", 0), adapter))
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        profile = dict(timeout_s=5, options=dict(temperature=0, num_predict=256), think=False,
                       url=f"http://127.0.0.1:{server.server_port}")
        self.options = dict(mode="hybrid", roles=dict.fromkeys((PLAN, REVIEW, RESOLVE, RECHECK), (PROMPT, SCHEMA)),
                            routes=routes("E"), cloud=dict(profile, model=CLOUD), local=dict(profile, model=LOCAL),
                            connected=lambda: self.online, authorize_egress=lambda grant: self.allowed,
                            authorize=lambda req: req["context"]["task_id"] == "valid")

    def transport(self, provider, path, payload):
        self.sent.append(provider)
        self.after_send()
        return dict(model=payload["model"], choices=[dict(finish_reason="stop",
                    message=dict(role="assistant", content='{"room":"B"}'))],
                    usage=dict(prompt_tokens=25, completion_tokens=4))

    def ask(self, router, role, key="sample", **changes):
        context = dict(dict(task_id="valid", trace_id="trace", request_id=key, call_id=key), **changes)
        return router.ask(role, context, FACTS, 4)

    def test_deployment_profile_is_exactly_the_exercised_opt_in(self):
        base = Path(__file__).resolve().parents[1] / "model_provider" / "llamacpp"
        self.assertEqual(json.loads((base / "routes.json").read_bytes()), routes("C"))
        self.assertEqual(json.loads((base / "mission" / "routes.json").read_bytes()), routes("E"))
        self.assertEqual(routes("F"), routes("E"))
        self.assertEqual(routes("H"), routes("C"))

    def test_local_first_cloud_only_on_correction(self):
        with MissionRouting(**self.options) as router:
            for role in (PLAN, REVIEW, RESOLVE, RECHECK):
                self.assertEqual(self.ask(router, role, role), {"room": "B"})
        self.assertEqual(self.sent, ["llamacpp", "deepseek", "llamacpp", "deepseek"])
        self.assertEqual([r["decision"] for r in router.records], ["local_first", "review_conflict"] * 2)
        with self.assertRaisesRegex(ValueError, "model.closed"):
            self.ask(router, PLAN, "other")

    def test_offline_before_send_goes_local_without_a_cloud_grant(self):
        self.online = self.allowed = False
        with MissionRouting(**self.options) as router:
            self.ask(router, REVIEW)
            self.assertEqual(router.records[0]["decision"], "offline_before_send")
        self.assertEqual(self.sent, ["llamacpp"])

    def test_revoked_or_unauthorized_never_sends(self):
        self.allowed = False
        with MissionRouting(**self.options) as router:
            with self.assertRaisesRegex(ValueError, "egress_denied"):
                self.ask(router, RECHECK)
            with self.assertRaises(ValueError):
                self.ask(router, PLAN, "invalid", task_id="bad")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                self.ask(router, PLAN)
        self.assertEqual(self.sent, [])

    def test_task_or_connectivity_revoked_during_export_check(self):
        for loss in ("task", "network"):
            self.online = self.allowed = True

            def revoke(grant):
                if loss == "task":
                    self.allowed = False
                else:
                    self.online = False
                return True

            options = dict(self.options, authorize=lambda req: self.allowed, authorize_egress=revoke)
            with self.subTest(loss=loss), MissionRouting(**options) as router:
                with self.assertRaises(ValueError):
                    self.ask(router, REVIEW, loss)
                self.assertIsNone(router.records[-1]["proposal"])
        self.assertEqual(self.sent, [])

    def test_loss_in_flight_no_acceptance_or_fallback(self):
        self.after_send = lambda: setattr(self, "online", False)
        with MissionRouting(**self.options) as router:
            with self.assertRaisesRegex(ValueError, "withdrawn"):
                self.ask(router, RECHECK)
            self.assertIsNone(router.records[-1]["proposal"])
            with self.assertRaisesRegex(ValueError, "duplicate"):
                self.ask(router, RESOLVE)
        self.assertEqual(self.sent, ["deepseek"])

    def test_transport_failure_no_second_send(self):
        def fail():
            raise TimeoutError("private diagnostic")
        self.after_send = fail
        with MissionRouting(**self.options) as router:
            with self.assertRaises(ValueError):
                self.ask(router, REVIEW)
            self.assertNotIn("private diagnostic", str(router.records))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                self.ask(router, PLAN)
        self.assertEqual(self.sent, ["deepseek"])

    def test_profile_mixup_missing_policy_and_async_callbacks(self):
        async def yes(*unused):
            return True

        for patching in (dict(local=self.options["cloud"]), dict(cloud=self.options["local"]),
                         dict(mode="automatic"), dict(connected=None), dict(authorize_egress=None),
                         dict(roles={"foreign": (PROMPT, SCHEMA)}), dict(authorize_egress=yes), dict(connected=yes)):
            with self.assertRaises(ValueError):
                MissionRouting(**dict(self.options, **patching))
        self.assertEqual(self.sent, [])

    def test_route_changed_or_going_offline_does_not_retry(self):
        self.config.write_text(json.dumps(routes("B")), encoding="utf-8")
        with MissionRouting(**self.options) as router:
            with self.assertRaisesRegex(ValueError, "model.route_changed"):
                self.ask(router, PLAN)
        self.online = False
        with MissionRouting(**dict(self.options, mode="cloud", routes=routes("B"))) as router:
            with self.assertRaisesRegex(ValueError, "egress_denied"):
                self.ask(router, PLAN, "different")
        self.assertEqual(self.sent, [])
