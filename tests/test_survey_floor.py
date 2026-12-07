from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from http.server import ThreadingHTTPServer
import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import unittest

from edge_contracts.occupancy import Grid
from exploration import survey_floor
from exploration.survey_strategy import frontier
from exploration.survey_providers import MapStore
from exploration.survey_service import Handler
from exploration.survey_session import LOAD, PUBLISH, ROUTE, Survey


class Rover:
    def __init__(self):
        self.resets = 0
        self.pose_samples = []

    def begin(self, *, require_reset):
        assert require_reset
        self.resets += 1
        return 1_000_000_000

    def snapshot(self):
        return self.current


class FloorSurveyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sessions.json"
        self.store = MapStore(self.path.parent / "maps")
        self.rover = Rover()
        self.policy = dict(task_id="field-task", area="permitted-floor", scope="authorized_area",bounds=[0, 0, 3, 2],
                           keepouts=[], frame="explore_odom", source_node="/earth/mapper",
                           minimum_excursion_m=1., minimum_loop_area_m2=.5)
        self.cfg = dict(robot_id="test", environment="hardware", calibration_id="test-revision",
                        calibration_provenance={"source":"verified_calibration_receipt"}, floor_survey=self.policy,
                        area=dict(aliases=["legacy"], bounds=[-5,-5,5,5]), radius=.1, max_step=.6,
                        max_goals=20, timeout_s=900, clearance_margin_m=.1, allow_live_window=True)
        self.session = Survey(self.rover, self.cfg, self.path, self.path.parent, "http://unused")
        self.row = self.session.create("field-task", "field-task/step/1", "floor loop", {}, "survey",
                                       self.policy["area"], version="3")
        self.pin()
        self.start = [.5, .5]
        self.before = self.snap(900_000_000, self.start, 0, epoch=100_000_000)

    def pin(self):
        def service(row, name, body):
            row["bindings"][name] = {"binding":name}
            if name == PUBLISH:
                return self.store.publish(body)
            if name == LOAD:
                return self.store.load(body)
            self.fail("unexpected service " + name)
        self.session.service = service

    def snap(self, stamp, xy, ox, *, epoch=1_000_000_000):
        pose = dict(frame="explore_odom", x=xy[0], y=xy[1], yaw=0, speed=0, yaw_rate=0)
        return dict(stamp=stamp, ros_now_ns=stamp, pose_stamp_ns=stamp, map_header_ns=stamp, pose_header_ns=stamp, clock_domain="ros_system_time",
                    map_source="grid-gid", pose_source="pose-gid", map_owner="/earth/mapper",
                    pose_owner="/earth/mapper", map_epoch_ns=epoch, pose=pose, scan_m=3,
                    grid=dict(frame="explore_odom", width=4, height=4, resolution=.5,
                              origin=[ox, 0., 0.], cells=[0]*16))

    def admit(self):
        self.session.admit_mapping(self.row, self.before)
        self.session.advance_scan(self.session.scans.current(),self.before)
        first = self.snap(1_050_000_000,self.start,0)
        self.session.advance_scan(self.session.scans.current(),first)
        self.session.admit_mapping(self.row, first)
        self.assertEqual(self.rover.resets, 1)

    def observe(self, snapshot):
        self.session._floor_accumulator = survey_floor.observe(self.row, snapshot, self.session._floor_accumulator)
        self.session.scans.integrate(self.row["scan_id"],snapshot)
        self.row["coverage"] = survey_floor.coverage(self.row["grid"], self.policy)
        self.rover.current = snapshot

    def drive(self):
        self.admit()
        for i,(pos,origin) in enumerate([(self.start,0),([1.5,.5],1),([2.5,.5],1),([2.5,1.5],1),
                                        ([1.5,1.5],0),(self.start,0)]):
            self.observe(self.snap(1_100_000_000 + i*250_000_000, pos, origin))

    def stop(self, *, reason=None):
        end = self.rover.current
        self.session.publish(self.row, end, reason=reason)
        self.assertNotIn("map_ref", self.row.get("evidence", {}))
        for i in range(1,5):
            t = end["stamp"] + 100_000_000*i
            cur = self.snap(t, self.start, 0)
            self.rover.pose_samples.append(dict(cur["pose"], stamp_ns=t, publisher_id="pose-gid"))
            self.observe(cur)
        self.session.publish(self.row, self.rover.current)

    def test_actual_closed_trail_published_and_reloaded_after_worker_restart(self):
        self.drive()
        self.session.save()
        self.session = Survey(self.rover, self.cfg, self.path, self.path.parent, "http://unused")
        self.row = self.session.rows["field-task"]
        self.pin()
        self.observe(self.rover.current)
        self.stop()
        self.assertEqual(self.row["status"], "SUCCEEDED")
        evidence = self.row["evidence"]
        self.assertTrue(evidence["route"]["loop_observed"])
        self.assertGreaterEqual(evidence["stop"]["samples"], 3)
        self.assertEqual(evidence["initial_pose"]["x"], .5)
        self.assertNotIn("map_ref",evidence)
        self.assertEqual(self.session.scans.current()["state"],"OPEN")
        self.assertFalse(self.session.publish_sealed_window(self.row))
        self.session.scan_command(dict(action="end",scan_id=self.row["scan_id"],operation_id="user-save"))
        self.assertTrue(self.session.publish_sealed_window(self.row))
        ref = self.row["map_ref"]
        loaded = self.store.load({"map_id":ref["id"], "revision":ref["revision"]})
        grid = Grid(loaded["grid"])
        self.assertEqual(grid.width, 6)
        for p in (self.start, [2.5,1.5]):
            self.assertEqual(grid.cells[grid.index(p)], 0)
        self.assertEqual(self.rover.resets, 1)

    def test_unknowns_do_not_erase_observations_and_roi_coverage_counts_unseen_space(self):
        self.admit()
        self.observe(self.snap(1_100_000_000, self.start, 0))
        self.assertEqual(self.row["coverage"], {"known":16,"total":24,"unknown":8})
        other = self.snap(1_300_000_000, [.8,.5], 1)
        other["grid"]["cells"] = [-1] * 16
        self.observe(other)
        self.assertEqual(self.row["coverage"]["known"], 16)

    def test_partial_budget_and_retraced_corridor_can_return_home_without_success(self):
        self.drive()
        self.stop(reason="goal_budget")
        self.assertEqual((self.row["status"], self.row["evidence"]["map_status"]), ("BLOCKED","PARTIAL"))
        self.assertTrue(self.row["evidence"]["route"]["loop_observed"])
        self.assertFalse(self.row.get("promoted_navigation_map"))
        floor = deepcopy(self.row["floor"])
        floor["track"] = [[1,.5,.5],[2,2.5,.5],[3,.5,.5]]
        proof = survey_floor.loop_evidence(floor, self.row["grid"], self.start)
        self.assertTrue(proof["route_cells_observed"])
        self.assertEqual(proof["enclosed_area_m2"], 0)
        self.assertFalse(proof["loop_observed"])

    def test_no_reset_or_motion_for_wrong_task_or_missing_owner_or_start_in_exclusion(self):
        for key,value in (("task_id","other"),("source_node","/other"),("keepouts",[dict(center=self.start,radius=.2)])):
            prior = self.policy[key]
            self.policy[key] = value
            with self.assertRaises(ValueError):
                self.session.admit_mapping(self.row, self.before)
            self.policy[key] = prior
        self.assertEqual(self.rover.resets, 0)

    def test_map_pose_epoch_frame_lattice_and_clock_fail_closed(self):
        self.drive()
        cur = self.rover.current
        invalid = [dict(map_epoch_ns=7),dict(map_source="second"),dict(pose_source="second"),dict(map_owner=None),
                   dict(stamp=23, map_header_ns=23),dict(pose_stamp_ns=23, pose_header_ns=23),
                   dict(pose={**cur["pose"],"frame":"other"}), dict(grid={**cur["grid"],"origin":[.08,0,0]})]
        for delta in invalid:
            with self.subTest(delta=list(delta)), self.assertRaises(ValueError):
                self.observe({**cur,**delta})
        self.rover.current = {**cur,"map_epoch_ns":7}
        self.session.advance(self.row)
        self.assertEqual(self.row["status"],"BLOCKED")
        self.assertFalse(self.row.get("map_ref"))

    def test_clear_staging_elsewhere_requires_an_actual_return_route_and_stop(self):
        self.admit()
        self.observe(self.snap(1_100_000_000, self.start, 0))
        self.observe(self.snap(1_300_000_000, [2.2,.5], 1))
        calls=[]
        def service(row,name,body):
            calls.append(name)
            if name==ROUTE:
                self.assertEqual(body["goal"],self.start)
                return {"state":"PARTIAL","reason":"no_observed_departure"}
            return self.store.publish(body) if name==PUBLISH else self.store.load(body)
        self.session.service=service
        self.session.publish(self.row,self.rover.current)
        self.assertEqual(calls,[ROUTE])
        self.assertEqual(self.row["status"],"BLOCKED")
        self.assertIsNone(self.row["evidence"]["stop"])

    def test_stale_duplicate_or_moving_odometry_never_proves_stopped(self):
        self.drive()
        floor=self.row["floor"]
        t=self.rover.current["stamp"]
        floor["return_start_ns"]=t
        s=dict(self.rover.current["pose"],publisher_id="pose-gid")
        samples=[dict(s,stamp_ns=t+i*100_000_000) for i in range(1,5)]
        end=samples[-1]["stamp_ns"]
        for invalid in ([samples[-1]]*4, samples[:-1], [{**m,"publisher_id":"different"} for m in samples],
                        [*samples[:-1],{**samples[-1],"speed":.1}], [{**m,"x":.7} for m in samples]):
            self.assertIsNone(survey_floor.stop_receipt(floor,invalid,end))
        self.assertIsNotNone(survey_floor.stop_receipt(floor,samples,end))

    def test_read_only_http_scan_catalog_tile_cache_scope_and_manual_end(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        server.survey=self.session
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base=f"http://127.0.0.1:{server.server_address[1]}/scan-session"
        def post(action):
            body=dict(action=action,operation_id=action,scan_id="custom-scan")
            req=Request(base,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
            with urlopen(req,timeout=2) as resp: return json.load(resp)
        self.assertEqual(post("start")["state"],"STARTING")
        self.session.advance_scan(self.session.scans.current(),self.before)
        window=self.snap(1_100_000_000,self.start,0)
        self.session.advance_scan(self.session.scans.current(),window)
        with urlopen(base+"?id=custom-scan&view=local") as response:
            current=json.load(response)
        self.assertEqual(current["pose"]["stamp_ns"],"1100000000")
        tile=base+"?id=custom-scan&tile_x=0&tile_y=0"
        with urlopen(tile) as response:
            etag=response.headers["ETag"]
            self.assertEqual(json.load(response)["epoch_ns"],"1000000000")
        with self.assertRaises(HTTPError) as unchanged:
            urlopen(Request(tile,headers={"If-None-Match":etag}))
        self.assertEqual(unchanged.exception.code,304)
        with self.assertRaises(HTTPError) as missing:
            urlopen(base+"?id=custom-scan&tile_x=3&tile_y=4")
        self.assertEqual(missing.exception.code,404)
        self.assertEqual(post("end"),post("end"))
        with urlopen(base+"?id=custom-scan&view=local") as response:
            self.assertNotIn("pose",json.load(response))

    def test_public_segment_requires_matching_grounded_clearance_evidence_for_the_whole_path(self):
        self.admit()
        snap=self.snap(1_200_000_000,self.start,0)
        req=survey_floor.public_request(self.row,snap,self.start,[1.,.5],.38)
        yes=dict(req,decision="public",evidence_ref="a"*64,valid_until_ns=snap["stamp"]+600_000_000)
        self.assertEqual(survey_floor.public_decision(yes,req),"public")
        self.assertTrue(survey_floor.within_public_segment(yes,snap))
        self.assertFalse(survey_floor.within_public_segment(yes,{**snap,"pose":dict(x=.6,y=.72)}))
        for change in (dict(path_sha256="b"*64),dict(epoch_ns=0),dict(valid_until_ns=snap["stamp"]),dict(evidence_ref="")):
            with self.assertRaises(ValueError):
                survey_floor.public_decision({**yes,**change},req)
        self.row["floor"]["policy"]["scope"]="reachable_public_area"
        for decision,reason in (("unknown","visual_observation_pending"),("room_entry","room_entry")):
            self.session.service=lambda row,name,body:dict(body,decision=decision,reason=reason)
            self.session.start_leg(self.row,snap,dict(goal=[.9,.5]),"frontier")
            self.assertEqual(self.row["sequence"],0)
            self.assertFalse(self.row["active"])

    def test_public_frontier_exhaustion_requires_closed_measured_boundaries(self):
        # Entire right room is unknown. The only opening runs between y=1 and 2.
        raw = dict(frame="explore_odom",resolution=.5,width=12,height=7,origin=[0,0,0],cells=[100]*84)
        for y in range(1,6):
            for x in range(1,11):
                raw["cells"][y*12+x] = 0 if x < 5 else (-1 if x>5 else 100)
        for y in (2,3):
            raw["cells"][y*12+5] = 0
        cfg = dict(track=[[1,1.,1.]],policy={"bounds":[-20,-20,20,20]})
        baseline = deepcopy(raw)
        self.assertGreater(survey_floor.public_frontiers(raw,cfg,[1.,1.])[0]["open_frontier_cells"],0)
        cfg["room_boundaries"] = [dict(room_boundary_xy=[[2.5,1.],[2.5,2.]])]
        proof,planning = survey_floor.public_frontiers(raw,cfg,[1.,1.])
        self.assertTrue(proof["exhausted"])
        self.assertNotEqual(planning,raw)
        self.assertEqual(raw,baseline)
        cfg["room_boundaries"][0]["room_boundary_xy"][1][1] = 1.5
        self.assertFalse(survey_floor.public_frontiers(raw,cfg,[1.,1.])[0]["exhausted"])
        cfg["room_boundaries"] = []
        cfg["policy"]["bounds"] = [0,0,1.6,3.5]
        self.assertTrue(survey_floor.public_frontiers(raw,cfg,[1.,1.])[0]["resource_boundary_reached"])
        cfg["policy"]["bounds"] = [-20,-20,20,20]
        raw["cells"][2*12] = 0
        self.assertTrue(survey_floor.public_frontiers(raw,cfg,[1.,1.])[0]["resource_boundary_reached"])
        args = dict(grid=raw,pose=[1.,1.],bounds=cfg["policy"]["bounds"],footprint_radius=.1,max_step=1.)
        self.assertEqual(frontier(args)["reason"],"bounds_outside_grid")
        self.assertNotEqual(frontier({**args,"observed_window":True})["reason"],"bounds_outside_grid")

    def test_scope_outage_preserves_map_and_operation_and_stops_after_bounded_wait(self):
        self.admit()
        self.row["tool_version"]="3.1"
        self.row["floor"]["policy"]["scope"]="reachable_public_area"
        self.rover.current=self.snap(1_200_000_000,self.start,0)
        self.observe(self.rover.current)
        def offline(*args):
            raise OSError("offline")
        self.session.service=offline
        grid=deepcopy(self.row["grid"])
        plan={"goal":[.9,.5]}
        self.session.start_leg(self.row,self.rover.current,plan,"frontier")
        wait=deepcopy(self.row["scope_wait"])
        self.assertEqual(self.row["phase"],"WAITING_PUBLIC_SCOPE")
        self.session.service=lambda row,name,req:{**req,"decision":"unknown","reason":"visual_model_unavailable"}
        self.session.advance(self.row)
        self.assertEqual(self.row["scope_wait"]["deadline"],wait["deadline"])
        self.assertEqual(self.row["scope_wait"]["plan"],plan)
        self.row["scope_wait"]["deadline"]=0.
        self.session.advance(self.row)
        self.assertEqual(self.row["status"],"BLOCKED")
        self.assertEqual(self.row["evidence"]["scope_reason"],"visual_model_unavailable")
        self.assertEqual(self.row["evidence"]["map_status"],"PARTIAL")
        self.assertFalse(self.row["avoid"] or self.row.get("blocked_goals") or self.row["active"] or self.row["sequence"])
        self.assertEqual(self.row["grid"],grid)

    def test_motion_receipt_can_complete_a_measured_closed_public_area_with_unknown_rooms(self):
        self.drive()
        row=self.row
        row["tool_version"]="3.1"
        floor=row["floor"]
        floor["policy"].update(scope="reachable_public_area",bounds=[0.,0.,4.,3.])
        row["area"]=floor["policy"]["bounds"]
        raw=dict(frame="explore_odom",resolution=.25,width=16,height=12,origin=[0.,0.,0.],cells=[100]*192)
        for y in range(1,11):
            for x in range(1,15):
                raw["cells"][y*16+x] = 0 if x<12 else (100 if x==12 else -1)
        row["grid"]=raw
        self.session.update_semantic=lambda *_:None
        self.session.verify_scope_health=lambda _:None
        snap=self.rover.current
        self.session.map_step(row,snap)
        self.assertEqual(floor["return_reason"],"public_frontiers_exhausted")
        self.assertNotEqual(row["status"],"SUCCEEDED")
        for i in range(1,5):
            cur=self.snap(snap["stamp"]+100_000_000*i,self.start,0)
            self.rover.pose_samples.append(dict(cur["pose"],stamp_ns=cur["stamp"],publisher_id="pose-gid"))
        def offline(_):
            raise OSError("public service offline")
        self.session.verify_scope_health=offline
        self.session.publish(row,cur)
        self.assertEqual(row["phase"],"WAITING_PUBLIC_SCOPE")
        self.assertNotEqual(row["status"],"SUCCEEDED")
        self.session.verify_scope_health=lambda _:None
        self.session.publish(row,cur)
        self.assertEqual(row["status"],"SUCCEEDED")
        self.assertGreater(row["evidence"]["coverage"]["unknown"],0)
        self.assertTrue(row["evidence"]["public_frontiers"]["exhausted"])
        self.assertTrue(row["evidence"]["stop"] and row["evidence"]["route"]["loop_observed"])

    def test_room_boundary_requires_valid_correlated_geometry_and_source(self):
        self.admit()
        snap=self.snap(1_200_000_000,self.start,0)
        req=survey_floor.public_request(self.row,snap,self.start,[1.,.5],.38)
        room=dict(req,decision="room_entry",reason="path_intersects_doorway",service_version="1.0.1",
                  room_boundary_xy=[[.9,.2],[.9,.9]],room_boundary_ref="a"*64,source_sha256="b"*64,
                  evidence_ref="c"*64,valid_until_ns=snap["stamp"]+600_000_000)
        binding={"binding":"producer"}
        self.assertEqual(survey_floor.room_boundary(room,req,binding,snap["stamp"])["room_boundary_xy"],room["room_boundary_xy"])
        self.assertIsNone(survey_floor.room_boundary({**room,"reason":"room_floor_intersection"},req,binding,snap["stamp"]))
        for delta in (dict(path_sha256="d"*64),dict(room_boundary_xy=[[4.,8.],[4.,9.]]),
                      dict(room_boundary_ref=""),dict(source_sha256=""),dict(valid_until_ns=snap["stamp"])):
            with self.assertRaises(ValueError):
                survey_floor.room_boundary({**room,**delta},req,binding,snap["stamp"])
        with self.assertRaises(ValueError):
            survey_floor.room_boundary(room,req,{},snap["stamp"])

    def test_synchronized_but_wall_stale_samples_cannot_update_scan_or_mission(self):
        self.admit()
        snap=self.snap(2_100_000_000,self.start,0)
        snap["ros_now_ns"]+=2_000_000_000
        with self.assertRaises(ValueError):
            survey_floor.verify_source(self.row["floor"],snap)
        with self.assertRaises(ValueError):
            self.session.scans.integrate(self.row["scan_id"],snap)

    def test_explicit_pause_and_resume_after_a_real_gap_preserves_stationary_mission_only(self):
        self.admit()
        self.observe(self.snap(1_200_000_000,self.start,0))
        self.session.map_step = lambda row,snap: None
        for i,move in enumerate((0.,.4)):
            self.session.scan_command(dict(action="pause",operation_id=f"pause-{i}",scan_id=self.row["scan_id"]))
            self.session.advance(self.row)
            self.session.scan_command(dict(action="resume",operation_id=f"resume-{i}",scan_id=self.row["scan_id"]))
            new = self.snap(4_200_000_000 + i*3_000_000_000, [self.start[0]+move,self.start[1]],0)
            self.rover.current = new
            self.session.advance_scan(self.session.scans.current(),new)
            self.session.advance(self.row)
            if not move:
                self.assertEqual(self.row["status"],"RUNNING")
                self.assertEqual(len(self.row["floor"]["pause_segments"]),1)
            else:
                self.assertEqual(self.row["status"],"BLOCKED")
                self.assertEqual(self.row["floor"]["fault"],"scan_resume_pose_discontinuity")


if __name__ == "__main__":
    unittest.main()
