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
        self.assertTrue(any(b["type"] == "choice_chips" for b in missing_cap["blocks"]))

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


if __name__ == "__main__":
    unittest.main()
