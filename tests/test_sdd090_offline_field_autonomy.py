"""SDD-090 AC-1, AC-2, AC-5, AC-6: Offline field autonomy closing-gaps contract & regression suite."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
from threading import Barrier, Event, Thread
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

import planning  # noqa: E402
import skill_workflows  # noqa: E402
from analysis.orin_benchmark_gate import (  # noqa: E402
    evaluate_artifact_files,
    evaluate_orin_benchmark,
    parse_tegrastats_line,
)
from edge_contracts.errors import Refused  # noqa: E402
from exploration.checkpoint import SessionWalStore  # noqa: E402
from exploration.public_scope_service import accepted_scope_models, infer as infer_public_scope  # noqa: E402
from exploration.survey_providers import Handler as ProvidersHandler, SurveyProviderHTTP, build_provider_endpoints  # noqa: E402
from exploration.survey_service import Handler as SurveyHandler  # noqa: E402
from exploration.survey_session import (  # noqa: E402
    SEMANTIC,
    Survey,
    clear_inprocess_endpoints,
    register_inprocess_endpoints,
    request as survey_request,
    _preview_start,
)
from perception.semantic_local_bridge import (  # noqa: E402
    OfflineFacilitySignBackend,
    SemanticObservationRouter,
)


def _sha64(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _write_runtime_descriptors(reg_dir: Path, base_url: str = "http://127.0.0.1:8138") -> None:
    reg_dir.mkdir(parents=True, exist_ok=True)
    src_dir = ROOT / "capabilities/hardware-autonomy/runtime"
    for src_path in sorted(src_dir.glob("*.json")):
        doc = json.loads(src_path.read_text(encoding="utf-8"))
        ep = str(doc.get("endpoint") or "")
        if ep.startswith("http://127.0.0.1:8138"):
            doc["endpoint"] = base_url + ep[len("http://127.0.0.1:8138"):]
        (reg_dir / src_path.name).write_text(json.dumps(doc), encoding="utf-8")


class FakeRover:
    def __init__(self, grid: dict) -> None:
        self.grid = grid
        self.observations: list[dict] = []
        self.dispatched: list[tuple[str, list]] = []
        self.snapshot_value = {
            "stamp": 20_000_000_000,
            "scan_stamp_ns": 20_000_000_000,
            "pose_stamp_ns": 20_000_000_000,
            "ros_now_ns": 20_100_000_000,
            "scan_m": 2.5,
            "grid": grid,
            "pose": {"frame": "odom", "x": 0.0, "y": 0.0, "yaw": 0.0, "speed": 0.0, "yaw_rate": 0.0},
        }

    def begin(self, require_reset: bool = False) -> int:
        return 10_000_000_000

    def snapshot(self) -> dict:
        return self.snapshot_value

    def dispatch(self, op: str, goal: list) -> SimpleNamespace:
        self.dispatched.append((op, goal))
        return SimpleNamespace(accepted=True, detail="")

    def dispatch_path(self, op: str, points: list) -> SimpleNamespace:
        self.dispatched.append((op, points))
        return SimpleNamespace(accepted=True, detail="")


class TestSdd090OfflineFieldAutonomy(unittest.TestCase):
    def tearDown(self) -> None:
        clear_inprocess_endpoints()

    def test_preview_applies_only_registered_transform_for_selected_map(self):
        stamp = 10_000_000_000
        ref = {"id":"site", "frame":"map", "revision":"a"*64}
        basis = {"tracking_frame":"odom", "robot_base_frame":"base_link", "odom_epoch":"epoch-1",
                 "odom_boot_id":"boot-1", "tracking_source_gid":"odom-source", "status_gid":"pose-status"}
        origin = [31., 121., 10.]
        snap = {"grid":{"frame":"odom"}, "pose":{"frame":"odom","child_frame":"base_link","x":1.,"y":2.,"yaw":0.},
                "ros_now_ns":stamp+20_000_000, "pose_stamp_ns":stamp, "base_tracking":dict(basis,stamp_ns=stamp),
                "localization":dict(basis, aligned=True,global_frame="map",alignment_map_ref=ref,
                                    enu_origin=origin,localization_source_gid="align-source",
                                    tracking_stamp_ns=stamp,t_map_odom=[4.,-1.,0.])}
        self.assertEqual(_preview_start(snap,ref,{"enu_origin":origin}), ([5.,1.], None))
        self.assertEqual(_preview_start(snap,dict(ref,revision="b"*64),{"enu_origin":origin}), (None,"frame_mismatch"))
        # A reviewed transform must carry live obstacles into the map as well as the robot position.
        from exploration.survey_route import route
        from exploration.survey_session import LOAD, RESOLVE, ROUTE
        live = dict(frame="odom", origin=[-1.,0.,0.], width=40,height=40,resolution=.125,cells=[100]*1600)
        snap["grid"] = live
        published = dict(live, frame="map",origin=[3.,-1.,0.],cells=[0]*1600)
        def provider(row,name,args):
            if name == LOAD:
                return dict(status="ok",map_ref=ref,grid=published,semantic=[],manifest={"metadata":{"enu_origin":origin}})
            if name == RESOLVE:
                return {"state":"resolved","entrance_pose":[6.,1.,0.]}
            self.assertEqual(name,ROUTE)
            self.assertEqual(args["live_grid"]["origin"],published["origin"])
            return route(args)
        with tempfile.TemporaryDirectory() as tmp:
            survey = Survey(SimpleNamespace(snapshot=lambda:snap),dict(radius=.2,max_step=.75),
                            Path(tmp)/"session.json",Path(tmp),"http://localhost")
            request={"operation_id":"registered-route","version":"1.1","arguments":{"place":"门"}}
            with patch.object(survey,"_active_map_source", return_value=[{"area":[3.,-1.,8.,4.],"map_ref":ref}]), \
                    patch.object(survey,"service",side_effect=provider):
                blocked=survey.preview(request)
                self.assertEqual(blocked["state"],"BLOCKED")
                self.assertFalse(blocked["evidence"]["motion_dispatched"])
                live["cells"]=[0]*1600
                self.assertEqual(survey.preview(request)["state"],"SUCCEEDED")

    def _hardware_caps(self, *, include_preview: bool = True) -> dict:
        survey = json.loads((ROOT / "capabilities/hardware-autonomy/tools/survey-area.json").read_text(encoding="utf-8"))
        nav = json.loads((ROOT / "capabilities/hardware-autonomy/tools/navigate-survey-place.json").read_text(encoding="utf-8"))
        reloc = json.loads((ROOT / "capabilities/hardware-autonomy/tools/relocalize-outdoor-pose.json").read_text(encoding="utf-8"))
        preview = json.loads((ROOT / "capabilities/hardware-autonomy/tools/preview-survey-place.json").read_text(encoding="utf-8"))
        caps = {
            "survey_area": survey,
            "navigate_survey_place": nav,
            "relocalize_outdoor_pose": reloc,
            "status": {
                "id": "status",
                "version": "1.0.0",
                "description": "查询当前位置与状态",
                "effect": "read",
                "parameters": {},
            },
            "inspect": {
                "id": "inspect",
                "version": "1.0.0",
                "description": "按坐标巡检",
                "effect": "actuation",
                "parameters": {"points": "xy_list"},
            },
        }
        if include_preview:
            caps["preview_survey_route"] = preview
        return caps

    def test_ac1_four_way_intent_separation_query_preview_execute_and_post_report(self) -> None:
        """AC-1: Strictly separate read-only queries, route previews, motion execution, and arrive+report with 0 LLM calls."""
        caps_with_preview = self._hardware_caps(include_preview=True)
        caps_no_preview = self._hardware_caps(include_preview=False)

        def forbid_llm(*_a, **_kw):
            raise AssertionError("Standard 4-way hardware intents must execute with 0 LLM calls")

        with patch.dict(os.environ, {"EDGE_SKILL_WORKFLOWS": "1"}, clear=False):
            # 1) Read-only location / GNSS queries NEVER dispatch navigate_survey_place
            for q_text in ("我在哪", "我现在在哪里？", "查一下当前经纬度", "查询当前GPS坐标", "停在哪儿"):
                prov, steps = planning.plan(q_text, caps_no_preview, model_request=forbid_llm, use_skills=True)
                self.assertEqual(prov, "local", q_text)
                self.assertEqual([(s["tool"], s["args"]) for s in steps], [("status", {})], q_text)
                self.assertEqual(steps[0].get("status_frame"), "WGS84" if "经纬度" in q_text or "GPS" in q_text else None)

            # 2) Route preview / dry-run ("去这里怎么走") -> read-only preview_survey_route when installed,
            #    or deterministic Refused(planner.route_preview_only) when absent (NEVER motion!).
            rules = json.loads((ROOT / "plugins/skills/semantic-navigation.skill.json").read_text(encoding="utf-8"))["patterns"]
            for p_text, expected_place in json.loads((ROOT / "tests/fixtures/sdd090-route-questions.json").read_text(encoding="utf-8")):
                for rule in rules:
                    if rule["rule"] in ("nav.gnss_target", "nav.named_place"):
                        self.assertIsNone(re.fullmatch(rule["regex"], p_text, re.I), (p_text, rule["rule"]))
                self.assertIsNone(skill_workflows.match_direct_request(p_text, caps_with_preview), p_text)
                self.assertFalse(skill_workflows.station_direct_matches(p_text), p_text)
                prov_p, steps_p = planning.plan(p_text, caps_with_preview, model_request=forbid_llm, use_skills=True)
                self.assertEqual(prov_p, "local", p_text)
                self.assertEqual(steps_p[0]["tool"], "preview_survey_route", p_text)
                self.assertEqual(steps_p[0]["args"], {"place": expected_place}, p_text)

                with self.assertRaises(Refused) as ctx:
                    planning.plan(p_text, caps_no_preview, model_request=forbid_llm, use_skills=True)
                self.assertEqual(ctx.exception.code, "planner.route_preview_only")

            # 2b) Arrival-check questions must NEVER dispatch motion (0 motion, honest unknown refusal)
            for utterance, code in json.loads((ROOT / "tests/fixtures/sdd090-navigation-admission.json").read_text(encoding="utf-8")):
                self.assertIsNone(skill_workflows.match_direct_request(utterance, caps_with_preview), utterance)
                self.assertFalse(skill_workflows.station_direct_matches(utterance), utterance)
                with self.assertRaises(Refused) as arr_ctx:
                    planning.plan(utterance, caps_with_preview, model_request=forbid_llm, use_skills=True)
                self.assertEqual(arr_ctx.exception.code, code, utterance)

            _, steps = planning.plan("请问去最近的灭火器有多远？", caps_with_preview, model_request=forbid_llm, use_skills=True)
            self.assertEqual([(s["tool"], s["args"]) for s in steps], [("preview_survey_route", {"place":"最近的灭火器"})])
            with self.assertRaisesRegex(Refused, "actuation"):
                planning.plan("操作灭火器灭火", caps_with_preview, model_request=forbid_llm, use_skills=True)
            # An unrecognized question may use a read-only model planner; a model cannot grant a motion.
            proposal = {"steps":[{"tool":"navigate_survey_place", "args":{"place":"东侧大门"}}]}
            with patch.object(planning, "model_proposal", return_value=("test-model", proposal)) as model:
                with self.assertRaises(Refused) as blocked:
                    planning.plan("开到东侧大门安全不安全", caps_with_preview, use_skills=False)
                self.assertEqual(blocked.exception.code, "planner.query_read_only")
                offered = model.call_args.args[0]["capabilities"]
                self.assertTrue(offered)
                self.assertTrue(all(caps_with_preview[c["id"]]["effect"] == "read" for c in offered))

            # 2c) Scene-graph regressions: zone must NOT swallow unknown facility nouns, and multi-char Chinese numerals must NOT truncate
            from edge_contracts import scene_graph as sg
            field_graph = sg.build_scene_graph_from_markers(
                {"id": "field-las", "revision": "r1", "frame": "odom"},
                [
                    {"entity_id": "poi-fh1", "name": "1号消防栓", "category": "fire_hydrant", "ocr_text": "FH-01", "zone_label": "中心广场区", "state": "confirmed", "anchor": [-10.0, 48.0], "entrance_pose": [-10.0, 48.0, 0.0]},
                    {"entity_id": "poi-fh2", "name": "2号消防栓", "category": "fire_hydrant", "ocr_text": "FH-02", "zone_label": "林荫主干道区", "state": "confirmed", "anchor": [0.0, 48.0], "entrance_pose": [0.0, 48.0, 0.0]},
                    {"entity_id": "poi-fh3", "name": "3号消防栓", "category": "fire_hydrant", "ocr_text": "FH-03", "zone_label": "北区枢纽区", "state": "confirmed", "anchor": [10.0, 48.0], "entrance_pose": [10.0, 48.0, 0.0]},
                    {"entity_id": "poi-gw", "name": "建筑连廊入口", "category": "entrance", "ocr_text": "GATE-W", "zone_label": "连廊建筑区", "state": "confirmed", "anchor": [-13.6, 11.4], "entrance_pose": [-13.6, 11.4, 0.0]},
                ],
            )
            self.assertEqual(sg.resolve_scene_query(field_graph, "前往连廊建筑区的图书馆")["state"], "unknown")
            self.assertEqual(sg.resolve_scene_query(field_graph, "前往建筑连廊入口的图书馆")["state"], "unknown")
            self.assertEqual(sg.resolve_scene_query(field_graph, "巡检连廊建筑区所有图书馆设施")["state"], "unknown")
            self.assertEqual(sg.resolve_scene_query(field_graph, "前往连廊建筑区")["entity_id"], "poi-gw")
            self.assertEqual(sg.resolve_scene_query(field_graph, "巡检十一号消防栓")["state"], "unknown")
            self.assertEqual(sg.resolve_scene_query(field_graph, "去二十三号消防栓")["state"], "unknown")
            self.assertEqual(sg.resolve_scene_query(field_graph, "去一号消防栓")["entity_id"], "poi-fh1")

            # 3) Explicit motion execution ("去大厅" / "前往北纬31.2801, 东经121.5002")
            prov_m, steps_m = planning.plan("去大厅", caps_with_preview, model_request=forbid_llm, use_skills=True)
            self.assertEqual(prov_m, "skill/semantic_navigation@1.6.0")
            self.assertEqual([(s["tool"], s["args"]) for s in steps_m], [("navigate_survey_place", {"place": "大厅"})])

            prov_g, steps_g = planning.plan(
                "前往北纬31.2801, 东经121.5002", caps_with_preview, model_request=forbid_llm, use_skills=True
            )
            self.assertEqual(prov_g, "skill/semantic_navigation@1.6.0")
            self.assertEqual(steps_g[0]["tool"], "navigate_survey_place")

            # 4) Execute + post-arrival report ("去大厅，到了以后报告状态") -> 2-step deterministic plan!
            for c_text, expected_place in (
                ("去大厅，到了以后报告状态", "大厅"),
                ("前往走廊东侧的消防栓，到达后报告位置", "走廊东侧的消防栓"),
                ("前往经纬度(31.27,121.50)，到了以后报告状态", "经纬度(31.27,121.50)"),
                ("去北纬31.2801,东经121.5002，到达后汇报GPS坐标", "北纬31.2801,东经121.5002"),
            ):
                prov_c, steps_c = planning.plan(c_text, caps_with_preview, model_request=forbid_llm, use_skills=True)
                self.assertEqual(prov_c, "local", c_text)
                self.assertEqual(
                    [(s["tool"], s["args"]) for s in steps_c],
                    [("navigate_survey_place", {"place": expected_place}), ("status", {})],
                )
                self.assertEqual(steps_c[1].get("status_frame"), "WGS84" if "汇报GPS坐标" in c_text else None)

            no_geographic_status = dict(caps_no_preview, nav_locate={"id": "nav_locate", "effect": "read", "parameters": {}})
            del no_geographic_status["status"]
            with self.assertRaises(Refused) as unavailable:
                planning.plan("查一下当前经纬度", no_geographic_status, model_request=forbid_llm, use_skills=True)
            self.assertEqual(unavailable.exception.code, "tool.gnss_unavailable")

    def test_language_admission_through_survey_to_counted_rover(self):
        caps = self._hardware_caps()
        grid = dict(width=60, height=60, resolution=0.1, frame="odom", origin=[-3.,-3.,0.], cells=[0]*3600)
        bounds = [-2.8,-2.8,2.8,2.8]
        zone = dict(zone_id="hall", name="连廊建筑区", bounds=[-2.8,-2.8,0.,2.8])
        config = dict(robot_id="test-site", calibration_id="test-cal", radius=.20, max_step=.85,
                      area=dict(aliases=["外场"], bounds=bounds), execution_mode="continuous_path",
                      observed_prefix=False, max_goals=12, timeout_s=120)
        rover = FakeRover(grid)
        ledger = {}
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            directory = root / "runtime"
            _write_runtime_descriptors(directory)
            endpoints = build_provider_endpoints(root / "maps", role="all")
            register_inprocess_endpoints("http://127.0.0.1:8138", endpoints, directory=directory)
            survey = Survey(rover, config, root / "survey.json", directory, "http://test-agent")
            if survey._wal_store:
                stack.callback(survey._wal_store.close)
            samples = []
            for label, category, point in (("东侧大门","exit",[1.7,-1.4]), ("建筑连廊入口","entrance",[-1.7,.4]),
                                           ("1号消防栓","fire_hydrant",[1.7,1.2])):
                for idx, pose in enumerate(([point[0]-1.,point[1],0.], [point[0],point[1]-1.,1.57])):
                    samples.append(dict(label=label, category=category, point=point, pose=pose, frame="odom",
                                        source_id="camera", source_kind="offline_facility_ocr", confidence=.95,
                                        evidence_ref=_sha64(f"{label}-{idx}"), stamp_s=10.+idx))
            assessed = endpoints["/semantic"](dict(grid=grid,map_id="field",frame="odom",observations=samples,
                multi_instance=True,pose=[0.,0.],bounds=bounds,footprint_radius=.20,zones=[zone]))
            self.assertEqual({m["name"] for m in assessed["candidates"] if m["state"]=="confirmed"},
                             {"东侧大门","建筑连廊入口","1号消防栓"})
            published = endpoints["/publish"](dict(map_id="field",operation_id="publish-field",state="COMPLETE",
                robot_id="test-site",calibration_id="test-cal",stamp_ns=20_000_000_000,reason="test-site",
                grid=grid,semantic=assessed["candidates"],scene_graph=assessed["scene_graph"],bounds=bounds))
            survey.register_hd_map(dict(map_ref=published["map_ref"],promote=True))

            def site_request(url, *args, **kwargs):
                if url.startswith("http://test-agent/agent/tasks?"):
                    return ledger
                return survey_request(url, *args, **kwargs)

            stack.enter_context(patch("exploration.survey_session.request", side_effect=site_request))
            cases = (("开到东侧大门了吗？","planner.arrival_status_unknown"),
                     ("走到东侧大门之前先等我确认","planner.confirmation_required"),
                     ("前往连廊建筑区的图书馆","BLOCKED"), ("巡检十一号消防栓","BLOCKED"),
                     ("开到东侧大门","RUNNING"))
            readings = []
            for index,(text,expected) in enumerate(cases):
                with self.subTest(text=text):
                    before = len(rover.dispatched)
                    if expected.startswith("planner."):
                        with self.assertRaises(Refused) as refused:
                            planning.plan(text, caps, use_skills=True)
                        self.assertEqual(refused.exception.code, expected)
                        receipt = dict(state="REJECTED", code=refused.exception.code)
                    else:
                        provider, steps = planning.plan(text, caps, use_skills=True)
                        step, = steps
                        self.assertEqual(step["tool"],"navigate_survey_place")
                        key=f"test-nav-{index}"
                        op=key+"/step/1"
                        ledger.update(id=key,text=text,state="RUNNING",provider=provider,steps=[dict(step,operation_id=op)])
                        wire=dict(operation_id=op,version=step["version"],arguments=step["args"],
                                  trace=dict(task_id=key,parent_event_id="test-request"))
                        self.assertEqual(survey.poll("navigate",wire)["state"],"RUNNING")
                        survey.nav_step(survey.rows[key], rover.snapshot())
                        result=survey.poll("navigate",wire)
                        self.assertEqual(result["state"],expected,result)
                        receipt = dict(state=result["state"], task_id=key, operation_id=op,
                                       destination=survey.rows[key].get("destination"))
                        if expected=="BLOCKED":
                            self.assertEqual(result["evidence"]["destination"]["state"],"unknown")
                        else:
                            self.assertEqual(survey.rows[key]["destination"]["name"],"东侧大门")
                    self.assertEqual(len(rover.dispatched)-before, int(expected=="RUNNING"))
                    readings.append(dict(text=text, dispatch_before=before, dispatch_after=len(rover.dispatched), **receipt))
            if report_path := os.getenv("SDD090_NAVIGATION_ADMISSION_EVIDENCE"):
                sources = ("agent/planning.py","agent/kernel/authorization.py","edge_contracts/skill_workflow.py",
                           "edge_contracts/scene_graph.py","exploration/survey_session.py",
                           "plugins/skills/semantic-navigation.skill.json","tests/test_sdd090_offline_field_autonomy.py")
                Path(report_path).write_text(json.dumps(dict(map_ref=published["map_ref"], samples=readings,
                    scope="production planner, map registry, Survey admission and routing; fixture Agent ledger view and counted rover",
                    python=sys.version, source_sha256={p: hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in sources}),
                    ensure_ascii=False, indent=2)+"\n", encoding="utf-8")

    def test_numbered_entities_and_nearest_connected_entrance(self):
        from edge_contracts.scene_graph import resolve_scene_query
        def marker(key, name, x, ocr):
            return dict(entity_id=key, name=name, category="charging_dock", state="confirmed", fungible=True,
                        anchor=[x,0.], entrance_pose=[x,0.,0.], ocr_text=ocr)
        island = marker("island", "1号充电桩", 1., "CH-01")
        reachable = marker("connected", "11号充电桩", 3., "CH-11")
        walk_graph = dict(nodes={"start":[0.,0.],"island":[1.,0.],"connected":[3.,0.]},
                          edges=[{"from":"start","to":"connected","length_m":3.}])
        graph=dict(entities=[island,reachable], walk_graph=walk_graph)
        for name in ("最近的充电桩", "找一个充电桩"):
            selected=resolve_scene_query(graph, name, robot_pose=[0.,0.])
            self.assertEqual(selected["entity_id"],"connected")
            self.assertTrue(selected["topo_connected"])
            self.assertIn("island", selected["skipped_unavailable_ids"])
        for name in ("去十一号充电桩", "前往11号充电桩"):
            self.assertEqual(resolve_scene_query(graph,name)["entity_id"],"connected")
        self.assertEqual(resolve_scene_query(graph, "去一千零一号充电桩")["state"],"unknown")
        blocked=resolve_scene_query(graph,"最近的充电桩",robot_pose=[0.,0.],unavailable_entity_ids=["connected"])
        self.assertEqual(blocked["state"],"all_unavailable")
        disconnected=dict(graph, walk_graph=dict(walk_graph, edges=[]))
        self.assertEqual(resolve_scene_query(disconnected,"最近的充电桩",robot_pose=[0.,0.])["state"],"all_unavailable")
        self.assertEqual(resolve_scene_query(dict(entities=[island,reachable]),"最近的充电桩",robot_pose=[0.,0.])["entity_id"],"island")

    def test_ac2_self_built_map_save_restart_offline_multi_instance_navigation_and_preview(self) -> None:
        """AC-2: Routine Survey builds multi-instance map -> saves -> restarts offline -> navigates nearest, all, and by explicit ID."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg_dir = root / "runtime"
            maps_dir = root / "maps"
            sess_path = root / "state" / "sessions.json"
            _write_runtime_descriptors(reg_dir)

            # Free-space corridor grid (8m x 6m at 0.1m resolution = 80x60 = 4800 cells, all observed free = 0)
            grid = {
                "width": 80,
                "height": 60,
                "resolution": 0.1,
                "frame": "odom",
                "origin": [-4.0, -3.0, 0.0],
                "cells": [0] * 4800,
            }
            zones = [
                {"zone_id": "corridor_west", "name": "走廊西侧", "environment": "indoor", "polygon": [[-4.0, -3.0], [0.0, -3.0], [0.0, 3.0], [-4.0, 3.0]]},
                {"zone_id": "corridor_east", "name": "走廊东侧", "environment": "indoor", "polygon": [[0.0, -3.0], [4.0, -3.0], [4.0, 3.0], [0.0, 3.0]]},
            ]
            config = {
                "robot_id": "lingao-orin-nx",
                "calibration_id": "cal-sdd059-verified",
                "radius": 0.25,
                "clearance_margin_m": 0.15,
                "max_step": 0.85,
                "execution_mode": "continuous_path",
                "observed_prefix": True,
                "max_goals": 16,
                "max_refocus": 2,
                "timeout_s": 300,
                "navigation_map_id": "default-other-map",  # Prove promoted self-built map wins after restart!
                "zones": zones,
                "area": {"aliases": ["走廊"], "bounds": [-3.8, -2.8, 3.8, 2.8]},
            }

            with patch.dict(os.environ, {"EDGE_SESSION_WAL_MODE": "1"}, clear=False):
                # --- PHASE 1: Robot surveys corridor, sees 2 same-named fire hydrants + 1 dynamic pedestrian, publishes map ---
                endpoints_1 = build_provider_endpoints(maps_dir, role="all")
                register_inprocess_endpoints("http://127.0.0.1:8138", endpoints_1, directory=reg_dir)
                rover_1 = FakeRover(grid)
                survey_1 = Survey(rover_1, config, sess_path, reg_dir, "http://agent-offline")
                try:
                    s_row = survey_1.create("survey-corridor-1", "survey-corridor-1/step/1", "探索走廊", {}, "survey", "走廊")
                    s_row.update(
                        epoch_ns=10_000_000_000,
                        area=[-3.8, -2.8, 3.8, 2.8],
                        grid=grid,
                        coverage=survey_1.coverage(grid, [-3.8, -2.8, 3.8, 2.8]),
                        phase="EXPLORING",
                        initial_pose=dict(rover_1.snapshot_value["pose"]),
                    )
                    # Two independent robot poses (>= 0.25m apart) observing BOTH West hydrant (-2.2, 1.4) and East hydrant (2.4, 1.4),
                    # including two observations taken from the SAME pose to verify cluster-aware deduplication!
                    rover_1.observations = [
                        {
                            "frame": "odom", "source_id": "cam.offline.1", "source_kind": "offline_facility_ocr",
                            "label": "消防栓", "category": "hydrant", "evidence_ref": _sha64("west-v1"),
                            "stamp_s": 12.0, "confidence": 0.92, "point": [-2.2, 1.4], "pose": [-1.2, 0.2, 0.0],
                        },
                        {
                            "frame": "odom", "source_id": "cam.offline.2", "source_kind": "offline_facility_ocr",
                            "label": "消防栓", "category": "hydrant", "evidence_ref": _sha64("east-v1"),
                            "stamp_s": 12.1, "confidence": 0.94, "point": [2.4, 1.4], "pose": [-1.2, 0.2, 0.0],
                        },
                        {
                            "frame": "odom", "source_id": "cam.offline.dyn", "source_kind": "offline_facility_ocr",
                            "label": "行人", "category": "person", "evidence_ref": _sha64("dyn-p1"),
                            "stamp_s": 12.2, "confidence": 0.95, "point": [0.5, 0.5], "pose": [-0.9, 0.2, 0.0],
                        },
                        {
                            "frame": "odom", "source_id": "cam.offline.3", "source_kind": "offline_facility_ocr",
                            "label": "消防栓", "category": "hydrant", "evidence_ref": _sha64("west-v2"),
                            "stamp_s": 13.0, "confidence": 0.93, "point": [-2.18, 1.41], "pose": [-0.8, 0.2, 0.0],
                        },
                        {
                            "frame": "odom", "source_id": "cam.offline.4", "source_kind": "offline_facility_ocr",
                            "label": "消防栓", "category": "hydrant", "evidence_ref": _sha64("east-v2"),
                            "stamp_s": 13.1, "confidence": 0.96, "point": [2.42, 1.39], "pose": [1.2, 0.2, 0.0],
                        },
                    ]
                    for observation in rover_1.observations:
                        if observation["label"] == "消防栓":
                            observation["source_id"] = "d435"
                            observation["stamp_s"] = float(int(observation["stamp_s"]))
                            observation["evidence_ref"] = _sha64("captured-d435-frame-" + str(observation["stamp_s"]))
                    rover_1.observations.insert(2, dict(rover_1.observations[1]))
                    survey_1.update_semantic(s_row, rover_1.snapshot(), [0.0, 0.0])
                    confirmed = [c for c in s_row["candidates"] if c["state"] == "confirmed"]
                    self.assertEqual(len(confirmed), 2, "Both same-named fire hydrants must be confirmed via multi_instance")
                    self.assertEqual([len(c["observations"]) for c in confirmed], [2, 2])
                    self.assertEqual(len(s_row.get("rejected_dynamic") or []), 1, "Dynamic pedestrian must never enter global map")
                    self.assertIn("scene_graph", s_row)

                    survey_1.publish(s_row, rover_1.snapshot())
                    self.assertEqual(s_row["status"], "SUCCEEDED")
                    published_ref = dict(s_row["map_ref"])
                    by_zone = {c["zone_label"]: c for c in confirmed}
                    west_id = by_zone["走廊西侧"]["entity_id"]
                    east_id = by_zone["走廊东侧"]["entity_id"]
                finally:
                    if survey_1._wal_store is not None:
                        survey_1._wal_store.close()
                    clear_inprocess_endpoints()

                # --- PHASE 2: Full restart + network completely severed (urlopen raises URLError) ---
                endpoints_2 = build_provider_endpoints(maps_dir, role="all")
                register_inprocess_endpoints("http://127.0.0.1:8138", endpoints_2, directory=reg_dir)
                rover_2 = FakeRover(grid)
                # Robot wakes up at (-1.5, 0.0) -> closer to West hydrant (-2.2, 1.4) than East hydrant (2.4, 1.4)
                rover_2.snapshot_value["pose"] = {"frame": "odom", "x": -1.5, "y": 0.0, "yaw": 0.0, "speed": 0.0, "yaw_rate": 0.0}
                survey_2 = Survey(rover_2, config, sess_path, reg_dir, "http://agent-offline")
                try:
                    with patch("exploration.survey_session.urlopen", side_effect=URLError("network disconnected")):
                        # 2A. Read-only Route Preview ("最近的消防栓") dispatches ZERO motion & returns full provenance
                        request_body = {"operation_id":"preview-retry", "version":"1.1", "arguments":{"place":"最近的消防栓"}}
                        good = rover_2.snapshot_value
                        for faulty in (None, {**good,"pose_stamp_ns":1}, {**good,"pose":{**good["pose"],"x":float("nan")}},
                                       {**good,"pose":{**good["pose"],"frame":"unregistered"}}):
                            rover_2.snapshot_value = faulty
                            self.assertEqual(survey_2.preview(request_body)["state"], "BLOCKED")
                        rover_2.snapshot_value = good
                        self.assertEqual(survey_2.preview(request_body)["state"], "SUCCEEDED")
                        prev = survey_2.preview({"operation_id": "prev-op-1", "version": "1", "arguments": {"place": "最近的消防栓"}})
                        self.assertEqual(prev["state"], "SUCCEEDED")
                        self.assertFalse(prev["evidence"]["motion_dispatched"])
                        self.assertEqual(prev["evidence"]["destination"]["entity_id"], west_id)
                        self.assertGreater(prev["evidence"]["planned_length_m"], 0.3)
                        self.assertEqual(rover_2.dispatched, [])
                        # Idempotent replay vs conflict check on same operation_id
                        self.assertEqual(
                            survey_2.preview({"operation_id": "prev-op-1", "version": "1", "arguments": {"place": "最近的消防栓"}}),
                            prev,
                        )
                        with self.assertRaisesRegex(ValueError, "preview_operation_conflict"):
                            survey_2.preview({"operation_id": "prev-op-1", "version": "1", "arguments": {"place": "东侧消防栓"}})

                        # The resolver and dispatcher can be verified with a stationary rover.
                        # Arrival and stop are exercised by the separate moving-system acceptance.
                        nav_near = survey_2.create("nav-nearest", "nav-nearest/step/1", "去最近的消防栓", {}, "navigate", "最近的消防栓", "6")
                        survey_2.nav_step(nav_near, rover_2.snapshot())
                        self.assertEqual(nav_near["destination"]["entity_id"], west_id)
                        self.assertEqual(len(rover_2.dispatched), 1)
                        self.assertEqual(nav_near["status"], "RUNNING")
                        self.assertEqual(nav_near["map_ref"], published_ref)
                        self.assertEqual(nav_near["destination"]["zone_label"], "走廊西侧")
                        self.assertGreaterEqual(len(nav_near["destination"]["observation_sources"]), 2)
                        binding = dict(entity_id=east_id, label="消防栓", map_id=published_ref["id"], map_revision=published_ref["revision"])
                        for bad in ({**binding,"map_revision":"0"*64}, {**binding,"entity_id":"poi-missing"},
                                    {**binding,"label":"错名"}):
                            rejected = survey_2.create("bad-pick","bad-pick/step/1","去消防栓",{},"navigate","消防栓","6.2",entity_binding=bad)
                            before = len(rover_2.dispatched)
                            survey_2.nav_step(rejected, rover_2.snapshot())
                            self.assertEqual(rejected["status"], "BLOCKED")
                            self.assertEqual(len(rover_2.dispatched), before)

                        # A precise entity binding must select the eastern hydrant from the same starting pose.
                        nav_spec = survey_2.create(
                            "nav-specific", "nav-specific/step/1", "前往消防栓", {}, "navigate", "消防栓", "6.2",
                            entity_binding=binding
                        )
                        survey_2.nav_step(nav_spec, rover_2.snapshot())
                        self.assertEqual(nav_spec["destination"]["entity_id"], east_id)
                        self.assertEqual(nav_spec["destination"]["zone_label"], "走廊东侧")
                        self.assertEqual(nav_spec["status"], "RUNNING")

                        # Batch inspection orders both hydrants from the measured western starting pose.
                        nav_all = survey_2.create("nav-all", "nav-all/step/1", "巡检所有消防栓", {}, "navigate", "所有消防栓", "6")
                        survey_2.nav_step(nav_all, rover_2.snapshot())
                        self.assertEqual([s["entity_id"] for s in nav_all["tour_stops"]], [west_id, east_id])
                        # An Agent pause must cancel the existing leg once. The fake can confirm a core
                        # cancel, but supplies no gateway stop evidence; neither a pause nor a resume
                        # may convert that missing physical receipt into a success or another dispatch.
                        nav_spec["monitor_agent"] = True
                        stopped = []
                        rover_2.stop = stopped.append
                        rover_2.action_results = {}
                        rover_2.motion_events = []
                        rover_2.status = lambda op: SimpleNamespace(found=True, state="CANCELED")
                        paused = {"id":nav_spec["task_id"], "state":"PAUSED",
                                  "steps":[{"operation_id":nav_spec["operation_id"]}]}
                        with patch("exploration.survey_session.request", return_value=paused):
                            original_count = len(rover_2.dispatched)
                            survey_2.advance(nav_spec)
                            original_leg = nav_spec["active"]["id"]
                            self.assertEqual(stopped, [original_leg])
                            self.assertNotIn("stop_witness", nav_spec)
                            nav_spec["active"]["terminal_seen"] -= 3
                            survey_2.advance(nav_spec)
                            self.assertEqual(nav_spec["status"], "RECOVERY_REQUIRED")
                            self.assertNotIn("stop_witness", nav_spec)
                            self.assertEqual(stopped, [original_leg])
                            self.assertEqual(original_count, len(rover_2.dispatched))
                finally:
                    if survey_2._wal_store is not None:
                        survey_2._wal_store.close()

    def test_ac5_provider_version_handoff_inprocess_timeout_wal_retry_and_cpp_supervisor_contract(self) -> None:
        """AC-5: Same-URL v2 handoff bypasses v1 local callable, in-process timeout triggers, WAL retries on DB error, C++ checks verified."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg_dir = root / "runtime"
            _write_runtime_descriptors(reg_dir)

            calls = {"v1_inproc": 0, "v2_http": 0}

            def v1_handler(_body: dict) -> dict:
                calls["v1_inproc"] += 1
                return {"status": "ok", "impl": "v1_inproc", "map_id": "m1", "frame": "odom", "candidates": []}

            register_inprocess_endpoints("http://127.0.0.1:8138", {"/semantic": v1_handler}, directory=reg_dir)
            rover = FakeRover({"width": 10, "height": 10, "resolution": 0.2, "frame": "odom", "origin": [0, 0, 0], "cells": [0] * 100})
            survey = Survey(rover, {"radius": 0.25, "max_step": 0.8, "timeout_s": 60}, root / "sessions.json", reg_dir, "http://unused")
            row = {"bindings": {}}

            # v1.0.0 uses fast in-process handler
            r1 = survey.service(row, SEMANTIC, {"map_id": "m1"})
            self.assertEqual(r1["impl"], "v1_inproc")
            self.assertEqual(row["bindings"][SEMANTIC]["version"],
                             json.loads((reg_dir / "sdd058.semantic.json").read_text(encoding="utf-8"))["version"])

            # Hot-publish v2.0.0 descriptor on the EXACT SAME URL without clearing _INPROCESS_ENDPOINTS
            (reg_dir / "sdd058.semantic.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "id": "sdd058.semantic",
                    "version": "2.0.0",
                    "endpoint": "http://127.0.0.1:8138/semantic",
                    "provides": ["map.semantic_observe"],
                    "requires": [],
                }),
                encoding="utf-8",
            )

            class FakeHttpResp:
                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    return False

                def read(self, _n=-1):
                    calls["v2_http"] += 1
                    return json.dumps({"status": "ok", "impl": "v2_http", "map_id": "m1", "frame": "odom", "candidates": []}).encode("utf-8")

            with patch("exploration.survey_session.urlopen", return_value=FakeHttpResp()):
                r2 = survey.service(row, SEMANTIC, {"map_id": "m1"})
            self.assertEqual(r2["impl"], "v2_http", "Must execute v2 HTTP provider instead of stale v1 in-process function")
            self.assertEqual(row["bindings"][SEMANTIC]["version"], "2.0.0")
            self.assertEqual(calls, {"v1_inproc": 1, "v2_http": 1})

            # In-process timeout guard enforces declared timeout
            def hung_handler(_body: dict) -> dict:
                time.sleep(2.0)
                return {"status": "ok"}

            register_inprocess_endpoints("http://127.0.0.1:8199", {"/slow": hung_handler})
            t0 = time.monotonic()
            with self.assertRaises(TimeoutError):
                survey_request("http://127.0.0.1:8199/slow", {"x": 1}, timeout=0.08)
            self.assertLess(time.monotonic() - t0, 0.8)

            # SessionWalStore does NOT advance _row_digests if SQLite commit fails
            wal_json = root / "wal" / "sessions.json"
            wal_json.parent.mkdir(parents=True, exist_ok=True)
            store = SessionWalStore(wal_json, flush_interval_s=60.0)
            try:
                rows = {"t1": {"id": "t1", "status": "RUNNING", "phase": "EXPLORING", "steps": 1}}
                store.save(rows)
                rows["t1"]["steps"] = 2

                class FailingDb:
                    def __init__(self, real_db):
                        self._real = real_db
                        self.fail_once = True

                    def __enter__(self):
                        if self.fail_once:
                            self.fail_once = False
                            raise sqlite3.OperationalError("simulated disk I/O failure")
                        return self._real.__enter__()

                    def __exit__(self, *args):
                        return self._real.__exit__(*args)

                    def __getattr__(self, item):
                        return getattr(self._real, item)

                real_db = store.db
                store.db = FailingDb(real_db)
                with self.assertRaises(sqlite3.OperationalError):
                    store.save(rows)
                # Same dict retried verbatim MUST still be detected as dirty and written to SQLite!
                written = store.save(rows)
                self.assertGreater(written, 0)
                store.db = real_db
            finally:
                store.close()

            reloaded = SessionWalStore(wal_json, flush_interval_s=60.0)
            try:
                self.assertEqual(reloaded.load()["t1"]["steps"], 2)
            finally:
                reloaded.close()

        # Verify C++ AgentSupervisor enforces post-execute witness (`verified == true`) on HTTP 200
        cpp_src = (ROOT / "src/edge_core/src/agent_supervisor.hpp").read_text(encoding="utf-8")
        self.assertIn('field(reply.get(), "verified")', cpp_src)
        self.assertIn('if (fb_state == "SUCCEEDED" && fb_verified)', cpp_src)
        self.assertIn("supervisor.verification_required", cpp_src)
        self.assertIn('target_tool = "preview_survey_route"', cpp_src)

    def test_ac6_offline_facility_detector_local_scope_models_and_orin_benchmark_gate(self) -> None:
        """AC-6: Offline facility/OCR detector projects depth+intrinsics, public_scope accepts local models, benchmark gate audits artifacts."""
        backend = OfflineFacilitySignBackend(
            tag_catalog={
                "TAG-HYD-E": {
                    "label": "消防栓",
                    "category": "hydrant",
                    "ocr_text": "H-02",
                    "zone": "corridor_east",
                    "zone_label": "走廊东侧",
                    "environment": "indoor",
                }
            }
        )
        router = SemanticObservationRouter(frame="odom", visual_backend=backend)
        viz_snap = {
            "stamp_s": 100.0,
            "image_sha256": _sha64("frame-100"),
            "camera_intrinsics": {"fx": 600.0, "fy": 600.0, "cx": 320.0, "cy": 240.0},
            "extrinsic_base_cam": {"tx": 0.20, "ty": 0.0, "yaw": 0.0},
            "fiducial_detections": [
                {"tag_id": "TAG-HYD-E", "pixel_uv": [320.0, 240.0], "depth_m": 2.0, "confidence": 0.94},
                {"tag_id": "TAG-HYD-E", "pixel_uv": [320.0, 240.0], "depth_m": float("nan"), "confidence": 0.99},
            ],
            "facility_detections": [
                {"label": "行人", "category": "person", "body_xy": [1.5, 0.2], "confidence": 0.91},
            ],
        }
        out = router.process_viz_shm_snapshot(viz_snap, robot_pose=(1.0, 0.0, 0.0), stamp_s=100.05)
        self.assertEqual(len(out["global_observations"]), 1, "Valid static facility projected; NaN depth & dynamic person excluded")
        self.assertEqual(len(out["routed_local"]), 1, "Dynamic person routed strictly to short-TTL local obstacle layer")
        g_obs = out["global_observations"][0]
        self.assertEqual(g_obs["label"], "消防栓")
        self.assertEqual(g_obs["ocr_text"], "H-02")
        self.assertAlmostEqual(g_obs["point"][0], 3.20, places=2)  # robot x=1.0 + cam tx=0.20 + depth=2.0
        self.assertAlmostEqual(g_obs["point"][1], 0.0, places=2)
        self.assertEqual(len(g_obs["evidence_ref"]), 64)

        # Stale snapshot skew is rejected safely (zero hallucinated observations)
        stale_out = router.process_viz_shm_snapshot(viz_snap, robot_pose=(1.0, 0.0, 0.0), stamp_s=102.0)
        self.assertEqual(stale_out["global_observations"], [])
        for missing in ("stamp_s", "image_sha256"):
            self.assertEqual(backend.detect({k:v for k,v in viz_snap.items() if k!=missing}, (0,0,0), 100.1), [])
        replayed = router.process_viz_shm_snapshot(viz_snap, robot_pose=(1.4,0.0,0.0), stamp_s=100.2)
        self.assertEqual(replayed["global_observations"][0]["evidence_ref"], g_obs["evidence_ref"])

        # public_scope_service supports configured offline edge VLM models while keeping deepseek-flash default
        self.assertEqual(accepted_scope_models(None), {"deepseek-flash"})
        fake_cap = SimpleNamespace(jpeg=b"jpeg-bytes", metadata={"image_sha256": _sha64("img"), "frame": "odom"})
        local_reply = {
            "model": "qwen2.5vl-edge",
            "done_reason": "stop",
            "observation": {"scene": "public"},
            "adapter": {
                "upstream_model": "qwen2.5vl-edge",
                "role_version": "1.0.0",
                "source_sha256": _sha64("src"),
                "event_id": "ev-1",
                "call_id": "call-1",
                "route_sha256": _sha64("route"),
            },
        }

        class FakeOpener:
            def open(self, _req, timeout=45):
                return io.BytesIO(json.dumps(local_reply).encode("utf-8"))

        with patch("exploration.public_scope_service.http.build_opener", return_value=FakeOpener()):
            with self.assertRaisesRegex(ValueError, "visual_model_receipt_invalid"):
                infer_public_scope("http://127.0.0.1:8134/vision", fake_cap)
            obs, rec = infer_public_scope(
                "http://127.0.0.1:8134/vision",
                fake_cap,
                accepted_models=("qwen2.5vl-edge", "deepseek-flash"),
            )
            self.assertEqual(obs, {"scene": "public"})
            self.assertEqual(rec["upstream_model"], "qwen2.5vl-edge")

        # Orin NX benchmark gate auditor verifies real 2026-12-07 artifact discrepancies AND tegrastats parsing
        base_path = ROOT / "artifacts/verification/sdd085-orin-nx-live-optimization-20261207/baseline-before.json"
        cand_path = ROOT / "artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json"
        audit = evaluate_artifact_files(base_path, cand_path)
        self.assertEqual(audit["overall_verdict"], "FAIL")
        self.assertEqual(audit["gates"]["single_scan_publisher"]["status"], "PASS")
        self.assertEqual(audit["gates"]["scan_rate_hz"]["status"], "PARTIAL")
        self.assertAlmostEqual(audit["gates"]["scan_rate_hz"]["observed_hz"], 4.98, places=2)
        self.assertEqual(audit["gates"]["idle_cpu_reduction"]["status"], "PARTIAL")
        self.assertAlmostEqual(audit["gates"]["idle_cpu_reduction"]["observed_pct"], 66.14, places=1)
        self.assertEqual(audit["gates"]["idle_memory_reduction"]["status"], "PASS")
        self.assertEqual(audit["gates"]["route_400x400_p95_ms"]["status"], "PASS")
        self.assertEqual(audit["gates"]["workload_error_accounting"]["status"], "FAIL")
        self.assertEqual(audit["gates"]["workload_error_accounting"]["observed_errors"], 150)

        tegra_sample = (
            "12-07-2026 11:30:01 RAM 3842/15656MB (lfb 1920x4MB) SWAP 0/0MB "
            "CPU [22%@1984,18%@1984,15%@1984,12%@1984] VDD_IN 11850mW/11200mW cpu@54.5C soc2@52.1C tj@56.0C"
        )
        parsed_t = parse_tegrastats_line(tegra_sample)
        self.assertIsNotNone(parsed_t)
        self.assertEqual(parsed_t["ram_used_mb"], 3842)
        self.assertEqual(parsed_t["rails_mw"]["VDD_IN"]["inst_mw"], 11850)

        clean_cand = json.loads(cand_path.read_text(encoding="utf-8-sig"))
        clean_cand["topic_audit"]["rates_hz"]["/scan"] = 9.95
        clean_cand["idle_steady_state"]["mean_edge_cpu_pct"] = 98.0
        clean_cand["active_workload"]["counters"]["errors"] = 0
        clean_audit = evaluate_orin_benchmark(
            json.loads(base_path.read_text(encoding="utf-8-sig")),
            clean_cand,
            tegrastats_lines=[tegra_sample],
        )
        self.assertEqual(clean_audit["overall_verdict"], "PASS")
        self.assertEqual(clean_audit["gates"]["board_thermal_and_power"]["status"], "PASS")
        del clean_cand["active_workload"]["counters"]["errors"]
        for samples, missing in (([],["peak_temp_c","peak_power_mw"]),
                                (["RAM 3000/16000MB"],["peak_temp_c","peak_power_mw"]),
                                (["RAM 3000/16000MB cpu@52.5C"],["peak_power_mw"]),
                                (["RAM 3000/16000MB VDD_IN 11850mW/11200mW"],["peak_temp_c"])):
            audit = evaluate_orin_benchmark(json.loads(base_path.read_text(encoding="utf-8-sig")),
                                            clean_cand, tegrastats_lines=samples)
            self.assertNotEqual(audit["overall_verdict"], "PASS")
            thermal=audit["gates"]["board_thermal_and_power"]
            self.assertEqual(thermal["status"], "FAIL")
            self.assertEqual(thermal["missing_fields"],missing)
            self.assertTrue(all(field in thermal["reason"] for field in missing))
            self.assertEqual(audit["gates"]["workload_error_accounting"]["status"], "NOT_RECORDED")

    def test_late_install_and_slow_provider_leave_other_queries_available(self):
        base = "http://fixture.invalid"
        all_entered = Barrier(9, timeout=3)
        release = Event()
        def slow(_body):
            all_entered.wait()
            if not release.wait(3):
                raise TimeoutError("test_release_missing")
            return {"result": "released"}

        try:
            paths = [f"/slow-{i}" for i in range(8)]
            register_inprocess_endpoints(base, {**dict.fromkeys(paths, slow), "/fast": lambda b: {"impl": "local"}})
            with ThreadPoolExecutor(max_workers=8) as clients:
                pending = [clients.submit(survey_request, base + path, {}, timeout=2) for path in paths]
                try:
                    all_entered.wait()
                    with self.assertRaisesRegex(TimeoutError, "saturated"):
                        survey_request(base + paths[0], {}, timeout=0.01)
                    self.assertEqual(survey_request(base + "/fast", {}, timeout=0.2), {"impl": "local"})
                    self.assertTrue(all(not f.done() for f in pending))
                finally:
                    release.set()
                self.assertTrue(all(f.result() == {"result": "released"} for f in pending))
            pin = {"plugin_id": "revealed", "plugin_version": "2", "binding": "new_digest"}
            with patch("exploration.survey_session.urlopen", return_value=io.BytesIO(b'{"impl":"v2_http"}')):
                self.assertEqual(survey_request(base + "/fast", {}, expected_pin=pin), {"impl": "v2_http"})
            with patch.dict(os.environ, {"EDGE_DISABLE_INPROCESS_PROVIDERS": "1"}):
                with patch("exploration.survey_session.urlopen", return_value=io.BytesIO(b'{"impl":"http"}')):
                    self.assertEqual(survey_request(base + "/fast", {}), {"impl": "http"})
        finally:
            release.set()
            clear_inprocess_endpoints()

    def test_eight_active_http_calls_preserve_provider_and_locked_survey_reads(self):
        def http(server, path, body=None):
            clock = time.perf_counter()
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body))
                response = conn.getresponse()
                return response.status, json.loads(response.read()), time.perf_counter() - clock
            finally:
                conn.close()

        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            endpoints = build_provider_endpoints(Path(temp)/"maps")
            paths = sorted(set(endpoints) - {"/resolve", "/scene-query"})
            self.assertEqual(len(paths), 8)
            entered = {path: Event() for path in paths}
            release = Event()
            def blocked(path):
                def run(body):
                    entered[path].set()
                    if not release.wait(3):
                        raise TimeoutError("test_release_missing")
                    return {"released": path}
                return run
            endpoints.update({path: blocked(path) for path in paths})
            providers = stack.enter_context(SurveyProviderHTTP(("127.0.0.1", 0), endpoints, ProvidersHandler))
            survey = Survey(None, {}, Path(temp)/"survey.json", None, None)
            survey.rows["active"] = dict(id="active", task_id="active", text="导航", kind="navigate", status="RUNNING",
                                         phase="PLANNING", operation_id="active/step/1", retries=0, active=None)
            survey.rows["fault"] = dict(id="fault", task_id="fault", text="故障", kind="navigate", status="BLOCKED",
                                        phase="BLOCKED", reason="观测超时")
            survey.save()
            status_http = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), SurveyHandler))
            status_http.survey = survey
            for server in (providers, status_http):
                thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
                thread.start()
                stack.callback(thread.join)
                stack.callback(server.shutdown)
            def slow_advance(row):
                row["phase"] = "uncommitted"
                survey.rows["fault"]["reason"] = "uncommitted"
                code, data, _ = http(providers, "/route", {})
                self.assertEqual((code, data), (200, {"released": "/route"}))
            stack.enter_context(patch.object(survey, "advance", slow_advance))
            measurements = []
            with ThreadPoolExecutor(max_workers=8) as clients:
                pending = []
                try:
                    for path in paths:
                        future = (clients.submit(survey.tick) if path == "/route"
                                  else clients.submit(http, providers, path, {}))
                        pending.append(future)
                        self.assertTrue(entered[path].wait(1), path)
                    def fast(server, path, expected, body=None):
                        code, data, elapsed = http(server, path, body)
                        measurements.append(dict(server="providers" if server is providers else "survey",
                                                 path=path, status=code, latency_ms=round(1000*elapsed, 3)))
                        self.assertEqual(code, expected, (path, data))
                        self.assertLess(elapsed, .5, path)
                        return data
                    self.assertTrue(all(not f.done() for f in pending))
                    self.assertTrue(fast(providers, "/route", 503, {})["retryable"])
                    self.assertEqual(fast(providers, "/health", 200)["status"], "ok")
                    diagnosis = fast(providers, "/diagnostics", 200)
                    self.assertEqual(diagnosis["active_by_path"], dict.fromkeys(paths, 1))
                    self.assertEqual(diagnosis["busy_rejections"], 1)
                    revision = "a"*64
                    ref = {"id":"test", "revision":revision, "digest":revision, "frame":"map"}
                    lookup = fast(providers, "/resolve", 200, {"query":"门", "map_ref":ref, "semantic":[]})
                    self.assertEqual(lookup["state"], "unknown")
                    current = fast(status_http, "/status?task_id=active", 200)
                    self.assertEqual(current["mission"]["phase"], "PLANNING")
                    self.assertTrue(current["projection"]["stale"])
                    self.assertGreater(current["projection"]["committed_at_s"], 0)
                    self.assertNotIn("stop_witness", current["mission"])
                    fault = fast(status_http, "/status?task_id=fault", 200)["mission"]
                    self.assertEqual(fault["diagnosis"]["boundary_kind"], "sensor_freshness_boundary")
                    self.assertEqual(fault["reason"], "观测超时")
                    self.assertIsNone(fast(status_http, "/status?task_id=absent", 200)["mission"])
                    for view in ("floor", "published"):
                        self.assertTrue(fast(status_http, "/status?view="+view, 503)["retryable"])
                    self.assertTrue(all(not f.done() for f in pending))
                finally:
                    release.set()
                for f in pending:
                    f.result()
            self.assertEqual(http(providers, "/diagnostics")[1]["active_by_path"], {})
            report = os.environ.get("SDD090_QUERY_ISOLATION_EVIDENCE")
            if report:
                Path(report).write_text(json.dumps({
                    "test": self.id(), "environment": sys.platform, "python": sys.version.split()[0],
                    "acquisition": "Loopback HTTP using production handlers. Eight registered provider functions wait on an Event; Survey.tick holds its writer lock in /route.",
                    "active_before_release": diagnosis["active_by_path"], "busy_rejections": diagnosis["busy_rejections"],
                    "measurements": measurements, "limit_ms": 500, "stored_fault": fault["diagnosis"],
                    "live_after_release": 0,
                }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def test_busy_status_after_restart_and_failed_save_only_reports_committed_facts(self):
        for wal in ("0", "1"):
            with self.subTest(wal=wal), tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, {"EDGE_SESSION_WAL_MODE":wal}))
                path = Path(temp)/"survey.json"
                survey = Survey(None, {}, path, None, None)
                survey.rows["old"] = dict(id="old", task_id="old", text="门", kind="navigate", status="BLOCKED",
                                          phase="BLOCKED", reason="旧诊断", stop_witness={"verified":True})
                survey.save()
                if survey._wal_store:
                    survey._wal_store.close()
                survey = Survey(None, {}, path, None, None)
                if survey._wal_store:
                    stack.callback(survey._wal_store.close)
                entered, release = Event(), Event()
                def writer():
                    with survey.lock:
                        survey.rows["old"]["reason"] = "未提交"
                        save = (patch.object(survey._wal_store, "save", side_effect=OSError("disk"))
                                if survey._wal_store else patch("exploration.survey_session.checkpoint", side_effect=OSError("disk")))
                        with save, self.assertRaises(OSError):
                            survey.save()
                        entered.set()
                        self.assertTrue(release.wait(3))
                with ThreadPoolExecutor(max_workers=1) as writer_thread:
                    writing = writer_thread.submit(writer)
                    try:
                        self.assertTrue(entered.wait(1))
                        code, result = survey.read_status("old")
                        self.assertEqual((code, result["mission"]["reason"]), (200, "旧诊断"))
                        self.assertNotIn("stop_witness", result["mission"])
                        self.assertIsNone(result["projection"]["committed_at_s"])
                        self.assertGreater(result["projection"]["captured_at_s"], 0)
                    finally:
                        release.set()
                    writing.result()

    def test_geographic_query_rejects_local_pose_and_requires_fresh_fix(self):
        from service import HttpCoreRobot
        robot = HttpCoreRobot("http://unused")
        frame = {"sensor": "rtk", "topic": "/rtk/gngga", "fresh": True, "age_s": 0.2,
                 "rtk": {"longitude": 121.5, "latitude": 31.28, "fix_quality": 4}}
        step = {"tool": "status", "args": {}, "status_frame": "WGS84"}
        for data in (frame, {**frame, "fresh": False}, {**frame, "age_s": 20},
                     {**frame, "rtk": {**frame["rtk"], "fix_quality": 0}}, {"x": 4, "y": 8}):
            with patch("service.urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
                if data is frame:
                    evidence = robot.run(step, "test/step/1", {"version": "1"})
                    self.assertEqual((evidence["frame"], evidence["latitude"]), ("WGS84", 31.28))
                else:
                    with self.assertRaises(Refused) as rejected:
                        robot.run(step, "test/step/1", {"version": "1"})
                    self.assertEqual(rejected.exception.code, "tool.gnss_unavailable")

        external = {"version": "1", "endpoint": "http://test/status"}
        geo = {"frame": "WGS84", "source": "/external/gnss", "fresh": True, "age_s": 0.25,
               "latitude": 31.28, "longitude": 121.50, "fix_quality": 4}
        for evidence in (None, geo, {"x": 4, "y": 8}, {**geo, "fresh": False}, {**geo, "source": ""}):
            with patch("service.host.invoke", return_value=evidence) as invoked:
                if evidence is None or evidence is geo:
                    self.assertEqual(robot.run(step, "test/step/1", external), evidence)
                else:
                    with self.assertRaises(Refused) as rejected:
                        robot.run(step, "test/step/1", external)
                    self.assertEqual(rejected.exception.code, "tool.gnss_unavailable")
                    self.assertIn("局部坐标", str(rejected.exception))
                invoked.assert_called_once()


class MapSelectionLedgerTest(unittest.TestCase):
    def test_replay_reopen_and_distinct_binding_conflict(self):
        from agent.kernel.ledger import Journal
        from edge_contracts.scene_graph import validate_entity_binding

        selection = dict(entity_id="door-2", label="门", map_id="site", map_revision="R2")
        for bad in ({**selection, "entity_id":"obs-门-2"}, {**selection, "map_revision":None},
                    {"label":"门"}, {**selection, "extra":True}):
            with self.assertRaises(ValueError):
                validate_entity_binding(bad)
        with tempfile.TemporaryDirectory() as tmp:
            for opening in range(2):
                journal = Journal(Path(tmp))
                try:
                    if not opening:
                        journal.create("one", "去门", entity_binding=selection)
                    self.assertEqual(journal.create("one","去门",entity_binding=selection)["entity_binding"], selection)
                    for different in (None, {**selection, "entity_id":"door-1"}, {**selection,"map_revision":"R1"}):
                        with self.assertRaises(Refused):
                            journal.create("one", "去门", entity_binding=different)
                    self.assertNotIn("entity_binding", journal.create("plain","去门"))
                finally:
                    journal.db.close()
                    journal.owner.close()

    def test_only_bound_compatible_transport_can_dispatch(self):
        from agent.kernel.worker import bind_map_selection
        from edge_contracts.descriptor import binding

        cap = json.loads((ROOT/"capabilities/hardware-autonomy/tools/navigate-survey-place.json").read_text(encoding="utf-8"))
        step = {"tool":cap["id"], "binding":binding(cap)}
        selection = dict(entity_id="door-2", label="门", map_id="site", map_revision="R2")
        for old in ({**cap,"accepts_entity_binding":False}, {**cap,"accepts_trace":False},
                    {**cap,"version":"6"}, {**cap,"_physical":{"binding":binding(cap)}}):
            with self.assertRaises(Refused):
                bind_map_selection([step], {cap["id"]:old}, selection)
            self.assertNotIn("entity_binding",step)
        bind_map_selection([step], {cap["id"]:cap}, selection)
        self.assertEqual(step["entity_binding"],selection)


if __name__ == "__main__":
    unittest.main()
