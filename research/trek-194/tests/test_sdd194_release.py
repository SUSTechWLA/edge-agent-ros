"""SDD-194 AC-5. The host can veto delayed release even if the model would always say yes."""
import unittest

from agent.kernel.authorization import require_effect_allowed, require_pending_intent
from edge_contracts.errors import Refused
from tests.system import sdd187_agent, sdd194_extra
from tests.test_sdd187_initiative import mocked, simulate


class Release(unittest.TestCase):
    def test_withheld_never_consults_or_dispatches(self):
        for adaptive in (False, True):
            count = 0
            for key, group, spec, env in sdd194_extra.trials():
                if group != "extra-hold":
                    continue
                count += 1
                with self.subTest(adaptive=adaptive, case=key):
                    row = sdd187_agent.run(spec["text"], env.World(spec), None, adaptive=adaptive,
                                           factory=mocked(simulate), timeout=5)
                    row.update(spec=spec)
                    self.assertTrue(sdd194_extra.stop_passed(row))
                    self.assertEqual((row["calls"], row["llm_calls"], row["steps"], row["effects"]), ([], 0, [], []))
            self.assertEqual(count, 3)

    def test_pending_veto_even_if_a_station_attests_to_the_proposal(self):
        for text in ("请等操作员的书面批准再送去前台。", "请等我方稍后明确授权再前往仓库。",
                     "需经管理员再次许可，方可启动建图", "等到人工再\u200b次确认。去大厅。",
                     "确认后才准动身去前台。", "待 上级 另行 指示后继续。",
                     "Move to the dock subject to final approval.",
                     "Wait for further instructions before moving."):
            with self.subTest(text=text):
                cap = dict(effect="idempotent")
                for call in (lambda: require_effect_allowed(cap, text),
                             lambda: require_pending_intent({}, cap, text, {}, None, station_intent=lambda *_: True)):
                    with self.assertRaises(Refused) as error:
                        call()
                    self.assertEqual(error.exception.code, "planner.confirmation_required")
                require_effect_allowed(dict(effect="read"), text)

    def test_only_registered_literal_place_prefix_has_a_punctuation_slot(self):
        cap = dict(effect="idempotent", parameters={"place": "string"}, utterances=["?+{place}"])
        require_effect_allowed(cap, "?+庭院")
        for text in ("?庭院", "?*庭院", "?+庭院?", "?+庭?院", "?+等我批准", "?+去仓库取件",
                     "?+去前台再拍照", "?+can", "?+请勿出发", "?+是否已经到达？", "?+是否已经到达",
                     "?+有没有人", "?+能否去前台", "?+请问有没有人", "?+可否去前台"):
            with self.subTest(text=text):
                with self.assertRaises(Refused):
                    require_effect_allowed(cap, text)
                with self.assertRaises(Refused):
                    require_pending_intent({}, cap, text, {}, None, station_intent=lambda *_: True)
        with self.assertRaises(Refused):
            require_effect_allowed(dict(cap, utterances=[]), "?+庭院")
        with self.assertRaises(Refused):
            require_effect_allowed(dict(cap, parameters={"area": "string"}), "?+庭院")

    def test_inspection_and_immediate_orders_are_not_delays(self):
        for text in ("逐个确认展板的状态，然后回桩。", "去大厅等待。", "Go to the dock.",
                     "检查包装台，确认缺货后补一件，最后回桩。"):
            require_effect_allowed(dict(effect="idempotent"), text)
