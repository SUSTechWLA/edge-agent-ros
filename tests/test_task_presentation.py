"""SDD-093 contract tests for edge_contracts.task_presentation (edge.task_presentation.v1)."""
from __future__ import annotations

import unittest

from edge_contracts.task_presentation import (
    MAX_BLOCKS,
    MAX_TABLE_ROWS,
    SCHEMA_VERSION,
    build_task_presentation,
    validate_presentation,
)


class TaskPresentationContractTest(unittest.TestCase):
    def test_builtin_archetypes_emit_valid_v1_schema(self):
        gnss = build_task_presentation({
            "id": "t-gnss",
            "text": "查一下当前经纬度",
            "state": "SUCCEEDED",
            "provider": "local",
            "steps": [{
                "tool": "status",
                "status": "SUCCEEDED",
                "status_frame": "WGS84",
                "evidence": {
                    "frame": "WGS84",
                    "latitude": 29.9334728,
                    "longitude": 120.5678651,
                    "fix_quality": 4,
                    "age_s": 0.12,
                    "source": "/rtk/gngga",
                },
            }],
        })
        self.assertEqual(gnss["schema"], SCHEMA_VERSION)
        self.assertEqual(gnss["kind"], "gnss_query")
        self.assertTrue(gnss["zero_motion"])
        self.assertTrue(any(a["kind"] == "copy" and "29.9334728" in a["text"] for a in gnss["actions"]))

        preview = build_task_presentation({
            "id": "t-prev",
            "text": "东侧大门怎么走？",
            "state": "SUCCEEDED",
            "provider": "local",
            "steps": [{
                "tool": "preview_survey_route",
                "status": "SUCCEEDED",
                "evidence": {
                    "motion_dispatched": False,
                    "planned_length_m": 35.95,
                    "travel_time_reason": "no_verified_route_speed",
                    "map_ref": {"frame": "odom"},
                    "destination": {"name": "东侧大门", "ocr_text": "GATE-E", "zone_label": "北区枢纽区"},
                    "planned_path": [[-15.6, 49.4], [0.0, 52.0], [18.0, 51.0]],
                },
            }],
        })
        self.assertEqual(preview["kind"], "route_preview")
        self.assertEqual(preview["map_overlay"]["kind"], "route_preview")
        self.assertEqual(len(preview["map_overlay"]["points"]), 3)
        self.assertTrue(any(a["id"] == "dispatch-preview" and a["requires_write"] for a in preview["actions"]))

    def test_producer_supplied_presentation_adopted_with_security_sanitization(self):
        custom_pres = {
            "schema": SCHEMA_VERSION,
            "kind": "equipment_inspection",
            "tone": "ok",
            "category": "设备巡检报告",
            "headline": "3 台配电柜红外巡检完成，温度均在安全范围内",
            "blocks": [
                {
                    "type": "gauge_list",
                    "title": "关键健康度",
                    "items": [
                        {"label": "电池电量", "value_text": "84%", "ratio": 0.84, "tone": "ok"},
                        {"label": "越界裁剪测试", "value_text": "150%", "ratio": 1.5, "tone": "warn"},
                    ],
                },
                {
                    "type": "table",
                    "title": "配电柜测温明细",
                    "columns": ["编号", "温度", "状态"],
                    "rows": [
                        ["CAB-01", {"text": "38.2 °C", "mono": True}, {"text": "正常", "tone": "ok"}],
                        ["CAB-02", {"text": "46.5 °C", "mono": True}, {"text": "关注", "tone": "warn"}],
                    ],
                },
                {
                    "type": "media",
                    "title": "现场抓拍",
                    "items": [
                        {"src": "/api/camera/latest.jpg", "alt": "配电柜", "caption": "D435 实拍"},
                        {"src": "javascript:alert(1)", "alt": "恶意脚本"},
                        {"src": "https://evil.example/tracker.png", "alt": "外链图像"},
                    ],
                },
                {
                    "type": "thermal_histogram",
                    "title": "红外直方图",
                    "data": {"bins": [12, 34, 8]},
                },
            ],
            "actions": [
                {"id": "recheck", "kind": "prefill", "label": "复测 CAB-02", "style": "primary", "prompt": "前往CAB-02复测温度"},
                {"id": "bad-link", "kind": "link", "label": "恶意链接", "href": "javascript:void(0)"},
                {"id": "ok-link", "kind": "link", "label": "打开复盘", "href": "#review"},
            ],
        }
        task = {
            "id": "t-equip-1",
            "text": "检查配电柜温度",
            "state": "SUCCEEDED",
            "provider": "skill/equipment-check",
            "steps": [{"tool": "inspect_cabinets", "status": "SUCCEEDED", "evidence": {"presentation": custom_pres}}],
        }
        out = build_task_presentation(task)
        self.assertEqual(out["schema"], SCHEMA_VERSION)
        self.assertEqual(out["category"], "设备巡检报告")
        self.assertTrue(out["zero_motion"])
        # Authoritative stepper is prepended automatically
        self.assertEqual(out["blocks"][0]["type"], "stepper")
        # Ratio clamped to 1.0
        gauges = next(b for b in out["blocks"] if b["type"] == "gauge_list")
        self.assertEqual(gauges["items"][1]["ratio"], 1.0)
        # Malicious media URLs stripped; only same-origin relative path remains
        media = next(b for b in out["blocks"] if b["type"] == "media")
        self.assertEqual(len(media["items"]), 1)
        self.assertEqual(media["items"][0]["src"], "/api/camera/latest.jpg")
        # Custom extension block preserved safely for frontend registerBlockRenderer
        custom = next(b for b in out["blocks"] if b["type"] == "thermal_histogram")
        self.assertEqual(custom["data"]["bins"], [12, 34, 8])
        # Malicious link stripped, safe hash link kept
        action_ids = [a["id"] for a in out["actions"]]
        self.assertIn("recheck", action_ids)
        self.assertIn("ok-link", action_ids)
        self.assertNotIn("bad-link", action_ids)

    def test_unknown_future_tool_auto_introspects_evidence_without_frontend_changes(self):
        task = {
            "id": "t-pump-1",
            "text": "查一下水泵房运行参数",
            "state": "SUCCEEDED",
            "provider": "authored/pump_reader@1.0.0",
            "steps": [{
                "tool": "read_pump_room",
                "status": "SUCCEEDED",
                "evidence": {
                    "pressure_m": 2.45,
                    "temperature_c": 31.8,
                    "battery_pct": 78.5,
                    "online": True,
                    "pumps": [
                        {"id": "P-01", "rpm": 1450, "state": "running"},
                        {"id": "P-02", "rpm": 0, "state": "standby"},
                    ],
                },
            }],
        }
        out = build_task_presentation(task)
        self.assertEqual(out["schema"], SCHEMA_VERSION)
        self.assertEqual(out["kind"], "custom_tool")
        types = [b["type"] for b in out["blocks"]]
        self.assertIn("metrics", types)
        self.assertIn("gauge_list", types)
        self.assertIn("table", types)
        self.assertIn("kv_list", types)

    def test_bounds_enforced_on_oversized_payloads(self):
        oversized = {
            "schema": SCHEMA_VERSION,
            "blocks": [
                {"type": "table", "columns": ["A"], "rows": [[f"r{i}"] for i in range(100)]},
                *[{"type": "text", "body": f"line {i}"} for i in range(30)],
            ],
        }
        clean = validate_presentation(oversized)
        self.assertIsNotNone(clean)
        self.assertLessEqual(len(clean["blocks"]), MAX_BLOCKS)
        self.assertEqual(len(clean["blocks"][0]["rows"]), MAX_TABLE_ROWS)

    def test_uncompletable_arbitrary_nl_tasks_return_clear_human_explanation_and_zero_motion(self):
        # Without authoritative capability registry / published map, NEVER fabricate hardcoded chips or "中心开阔广场"
        missing_cap = build_task_presentation({
            "id": "t-uncomp-1",
            "text": "去东侧大门录音并识别车牌号",
            "state": "BLOCKED",
            "provider": "local",
            "detail": "当前能力目录缺少任务要求的产物或测量：audio、recognition",
            "steps": [],
        })
        self.assertEqual(missing_cap["kind"], "boundary")
        self.assertTrue(missing_cap["zero_motion"])
        self.assertIn("缺少能力插件", missing_cap["category"])
        self.assertIn("语音录放", missing_cap["headline"])
        self.assertIn("识别", missing_cap["headline"])
        self.assertFalse(any(b["type"] == "choice_chips" for b in missing_cap["blocks"]))

        # When real capabilities + published places are provided, chips derive strictly from them (no site hardcoding!)
        site_caps = {
            "status": {"id": "status", "effect": "read", "parameters": {}},
            "preview_survey_route": {"id": "preview_survey_route", "effect": "read", "parameters": {"place": "string"}},
            "navigate_survey_place": {"id": "navigate_survey_place", "effect": "idempotent", "parameters": {"place": "string"}},
            "read_temperature": {"id": "read_temperature", "description": "读取室内温度", "effect": "read", "parameters": {}},
        }
        site_places = [
            {"entity_id": "poi-room201", "name": "二楼会议室", "zone_label": "研发楼二层", "map_id": "indoor-hq", "map_revision": "rev-7", "status": "confirmed"},
        ]
        missing_with_site = build_task_presentation(
            {
                "id": "t-uncomp-site",
                "text": "去录音",
                "state": "BLOCKED",
                "provider": "local",
                "detail": "当前能力目录缺少任务要求的产物或测量：audio",
                "steps": [],
            },
            capabilities=site_caps,
            published_places=site_places,
        )
        chip_block = next(b for b in missing_with_site["blocks"] if b["type"] == "choice_chips")
        labels = [c["label"] for c in chip_block["items"]]
        self.assertIn("前往 二楼会议室", labels)
        self.assertIn("读取室内温度", labels)
        self.assertFalse(any("中心开阔广场" in lbl or "消防栓" in lbl for lbl in labels))
        nav_chip = next(c for c in chip_block["items"] if c["label"] == "前往 二楼会议室")
        self.assertEqual(nav_chip["entity_binding"]["entity_id"], "poi-room201")
        self.assertEqual(nav_chip["entity_binding"]["map_revision"], "rev-7")

        out_of_scope = build_task_presentation({
            "id": "t-uncomp-2",
            "text": "今天杭州天气怎么样？",
            "state": "BLOCKED",
            "provider": "local",
            "detail": "需要连接部署方配置的模型规划器",
            "steps": [],
        })
        self.assertEqual(out_of_scope["kind"], "boundary")
        self.assertTrue(out_of_scope["zero_motion"])
        self.assertIn("超出当前指令范围", out_of_scope["category"])
        self.assertIn("无法完成该任务", out_of_scope["headline"])

    def test_dispatched_timed_out_motion_never_reported_as_zero_motion(self):
        # Dispatched motion step whose receipt timed out -> RECOVERY_REQUIRED / operation_id present, NO observed_xy
        timed_out = build_task_presentation({
            "id": "t-motion-timeout",
            "text": "巡检 (1.0, 0.0)",
            "state": "RECOVERY_REQUIRED",
            "provider": "local",
            "detail": "巡检回执超时，需按原操作 ID 对账",
            "steps": [{
                "tool": "inspect",
                "status": "FAILED",
                "operation_id": "t-motion-timeout/step/1",
                "args": {"points": [[1.0, 0.0]]},
                "evidence": {},
            }],
        })
        self.assertNotEqual(timed_out["kind"], "boundary")
        self.assertEqual(timed_out["kind"], "recovery_required")
        self.assertFalse(timed_out["zero_motion"])
        self.assertTrue(any(b["type"] == "callout" and "未派发运动" not in b.get("text", "") for b in timed_out["blocks"]))

        # Even if state is FAILED (not RECOVERY_REQUIRED) with dispatched operation_id and no motion_dispatched=False
        failed_after_dispatch = build_task_presentation({
            "id": "t-motion-failed",
            "text": "前往东侧大门",
            "state": "FAILED",
            "provider": "skill/semantic_navigation@1.6.0",
            "detail": "回执超时",
            "steps": [{
                "tool": "navigate_survey_place",
                "status": "FAILED",
                "operation_id": "t-motion-failed/step/1",
                "args": {"place": "东侧大门"},
                "evidence": {},
            }],
        })
        self.assertNotEqual(failed_after_dispatch["kind"], "boundary")
        self.assertFalse(failed_after_dispatch["zero_motion"])

        # Pre-motion provider refusal with explicit motion_dispatched=False IS proven zero-motion boundary
        pre_motion_blocked = build_task_presentation({
            "id": "t-pre-motion-blocked",
            "text": "前往火星基地",
            "state": "BLOCKED",
            "provider": "skill/semantic_navigation@1.6.0",
            "detail": "地图中没有与该名称匹配的地点",
            "steps": [{
                "tool": "navigate_survey_place",
                "status": "BLOCKED",
                "operation_id": "t-pre-motion-blocked/step/1",
                "args": {"place": "火星基地"},
                "evidence": {"motion_dispatched": False},
            }],
        })
        self.assertEqual(pre_motion_blocked["kind"], "boundary")
        self.assertTrue(pre_motion_blocked["zero_motion"])

    def test_status_query_never_splices_velocity_across_timestamps_and_ambiguous_preserves_entity_binding(self):
        # Status receipt has linear speed=0.0 at t1, lacks yaw_rate; snapshot has live odom at t2 with w=0.0
        # Presentation must NOT splice snapshot's w into ev to claim "底盘已静止停稳"
        status_pres = build_task_presentation(
            {
                "id": "t-stat-partial",
                "text": "车停稳了吗？",
                "state": "SUCCEEDED",
                "provider": "local",
                "steps": [{
                    "tool": "status",
                    "status": "SUCCEEDED",
                    "evidence": {"frame": "odom", "x": 1.0, "y": 2.0, "yaw": 0.0, "speed": 0.0},
                }],
            },
            snapshot={"sources": {"odom": {"fresh": True, "data": {"x": 5.0, "y": 6.0, "v": 0.4, "w": 0.0}}}},
        )
        m_block = next(b for b in status_pres["blocks"] if b["type"] == "metrics")
        vel_item = m_block["items"][2]
        verdict_item = m_block["items"][3]
        self.assertIn("角速未上报", vel_item["value"])
        self.assertNotIn("底盘已静止停稳", verdict_item["value"])
        self.assertIn("未判定停稳", verdict_item["value"])

        # Same-name ambiguous candidates preserve full server entity_binding (entity_id + map_id + map_revision)
        amb_pres = build_task_presentation({
            "id": "t-amb-same-name",
            "text": "去充电桩",
            "state": "BLOCKED",
            "detail": "该名称对应多个地点",
            "steps": [{
                "tool": "navigate_survey_place",
                "status": "BLOCKED",
                "evidence": {
                    "motion_dispatched": False,
                    "map_ref": {"id": "site-map-1", "revision": "rev-42"},
                    "destination": {
                        "state": "ambiguous",
                        "map_ref": {"id": "site-map-1", "revision": "rev-42"},
                        "candidates": [
                            {"entity_id": "poi-east", "name": "充电桩", "zone_label": "东区", "state": "confirmed"},
                            {"entity_id": "poi-west", "name": "充电桩", "zone_label": "西区", "state": "confirmed"},
                        ],
                    },
                },
            }],
        })
        self.assertEqual(amb_pres["kind"], "ambiguous")
        chips = next(b for b in amb_pres["blocks"] if b["type"] == "choice_chips")["items"]
        self.assertEqual(len(chips), 2)
        self.assertEqual(chips[0]["entity_binding"], {"entity_id": "poi-east", "label": "充电桩", "map_id": "site-map-1", "map_revision": "rev-42"})
        self.assertEqual(chips[1]["entity_binding"], {"entity_id": "poi-west", "label": "充电桩", "map_id": "site-map-1", "map_revision": "rev-42"})



    def test_historical_cards_cannot_override_dispatch_or_invent_speed(self):
        stale = {"schema": SCHEMA_VERSION, "kind": "boundary", "zero_motion": True,
                 "headline": "旧的结论", "blocks": [], "actions": []}
        recovery = build_task_presentation({
            "id": "held", "state": "RECOVERY_REQUIRED", "presentation": stale,
            "steps": [{"tool":"inspect", "operation_id":"held/step/1", "ros_binding":"bound"}],
        })
        self.assertEqual(recovery["kind"], "recovery_required")
        self.assertFalse(recovery["zero_motion"])
        self.assertIn("已派发运动，结果待核对", str(recovery["blocks"]))
        status = build_task_presentation({
            "id":"old-read", "state":"SUCCEEDED", "presentation":dict(stale,kind="status_query"),
            "steps":[{"tool":"status", "evidence":{"stopped":True,"stop_witness":{},"w":0.12}}],
        }, snapshot={"sources":{"odom":{"fresh":True,"data":{"v":0.6,"w":0.0}}}})
        self.assertIn("线速未上报 · 0.120 rad/s", str(status["blocks"]))
        self.assertNotIn("已停稳", str(status))
        self.assertNotIn("0.600", str(status))
        self.assertNotEqual(status["headline"], "旧的结论")

    def test_ambiguous_candidates_with_source_conflicts_cannot_prefill_navigation(self):
        destination = {"state":"ambiguous","map_ref":{"id":"site","revision":"r1"},"candidates":[
            {"name":"充电桩","entity_id":"poi-new","state":"proposed"},
            {"name":"充电桩","entity_id":"poi-old","state":"confirmed","map_revision":"r0"},
            {"name":"充电桩","entity_id":"??","state":"confirmed"},
            {"name":"充电桩","entity_id":"poi-present","state":"confirmed"},
        ]}
        task={"id":"amb","state":"BLOCKED","steps":[{"tool":"navigate_survey_place",
              "evidence":{"destination":destination,"motion_dispatched":False}}]}
        def enabled():
            card=build_task_presentation(task)
            items=next(block["items"] for block in card["blocks"] if block["type"]=="choice_chips")
            return [chip["entity_binding"]["entity_id"] for chip in items if "entity_binding" in chip]
        self.assertEqual(enabled(), ["poi-present"])
        task["steps"][0]["evidence"]["map_ref"]={"id":"other-site","revision":"r1"}
        self.assertEqual(enabled(), [])

if __name__ == "__main__":
    unittest.main()
