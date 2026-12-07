"""Console requests the configured Survey owner and only relays explicit same-origin operations."""
from functools import partial
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
from threading import RLock, Thread
from types import SimpleNamespace
from unittest import TestCase, mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from exploration_mission import read_mission, scan_session


class ScanProxy(TestCase):
    def test_published_map_and_task_evidence_have_distinct_proxy_queries(self):
        h = mock.Mock()
        h.observer.environment = "simulation"
        with mock.patch.dict(os.environ, {"EDGE_SURVEY_URL":"http://127.0.0.1:8139"}), mock.patch("exploration_mission._relay") as relay:
            read_mission(h, {"view":["published"]})
            self.assertEqual(relay.call_args.args[2:], ("GET", "/status?view=published"))
            read_mission(h, {"task_id":["old-task"]})
            self.assertEqual(relay.call_args.args[2:], ("GET", "/status?task_id=old-task"))
            read_mission(h, {"view":["published"], "task_id":["old-task"]})
            self.assertEqual(h.respond.call_args.args[0], 400)
            self.assertEqual(relay.call_count, 2)

    def test_real_console_http_to_survey_owner_signed_tiles_and_saved_scan(self):
        from main import Handler as Console
        from exploration.scan_store import ScanStore
        from exploration.survey_service import Handler as Owner
        from exploration.survey_session import Survey

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = ScanStore(Path(temp.name) / "scan.db")
        survey = SimpleNamespace(scans=store, lock=RLock(), _scan_live=None)
        survey.scan_command = partial(Survey.scan_command, survey)
        survey.scan_view = partial(Survey.scan_view, survey)

        def serve(handler, **fields):
            server=ThreadingHTTPServer(("127.0.0.1",0), handler)
            vars(server).update(fields)
            thread=Thread(target=server.serve_forever, kwargs={"poll_interval":.02}, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(thread.join)
            self.addCleanup(server.shutdown)
            return "http://127.0.0.1:"+str(server.server_port)

        owner = serve(Owner, survey=survey)
        observer=SimpleNamespace(environment="simulation", history=None)
        console=serve(partial(Console,observer=observer))+"/api/scan-session"
        def query(suffix="", body=None, headers=None):
            data=json.dumps(body).encode() if body else None
            req=Request(console+suffix, data=data, headers={"Content-Type":"application/json", **(headers or {})})
            with urlopen(req, timeout=2) as response:
                return json.load(response), response.headers.get("ETag")

        with mock.patch.dict(os.environ, {"EDGE_SURVEY_URL":owner,"EDGE_CONSOLE_OBSERVE_ONLY":"0"}):
            start={"action":"start","scan_id":"act","operation_id":"test/step/1"}
            receipt,_=query(body=start)
            self.assertEqual(query(body=start)[0],receipt)
            store.transition("act","STARTING","OPEN",epoch_ns="100",frame="map",source_node="/owner",
                             map_source="map-gid",pose_source="pose-gid",clock_domain="fixture")
            for ns, x in [(200,0),(300,-6.5)]:
                snap=dict(stamp=ns,ros_now_ns=ns,pose_header_ns=ns,map_header_ns=ns,pose_stamp_ns=ns,map_epoch_ns=100,
                          map_source="map-gid",pose_source="pose-gid",map_owner="/owner",pose_owner="/owner",
                          clock_domain="fixture",pose=dict(x=x,y=0.,yaw=0.,frame="map"),
                          grid=dict(width=2,height=1,resolution=.1,frame="map",origin=[x,0,0],cells=[100,0]))
                store.integrate("act",snap)
            tile, etag=query("?id=act&tile_x=-2&tile_y=0")
            self.assertEqual(tile["grid"]["cells"][63],100)
            self.assertEqual(tile["epoch_ns"],"100")
            self.assertTrue(etag)
            with self.assertRaises(HTTPError) as unchanged:
                query("?id=act&tile_x=-2&tile_y=0",headers={"If-None-Match":etag})
            self.assertEqual(unchanged.exception.code,304)
            with self.assertRaises(HTTPError) as foreign:
                query(body={"action":"end","scan_id":"act","operation_id":"end"},headers={"Origin":"http://unrelated"})
            self.assertEqual(foreign.exception.code,403)
            self.assertEqual(query()[0]["active_scan_id"],"act")
            end={"action":"end","scan_id":"act","operation_id":"test/step/2"}
            saved=query(body=end)[0]
            self.assertEqual(query(body=end)[0],saved)
            self.assertEqual(query("?id=act")[0]["session"]["scan_ref"],saved["scan_ref"])
            self.assertNotIn("pose",query("?id=act&view=local")[0])

    def test_explicit_only_bounded_queries_and_read_only_commands(self):
        h=mock.Mock()
        h.observer.environment="hardware"
        with mock.patch.dict(os.environ,{"EDGE_SURVEY_URL":"http://127.0.0.1:8139","EDGE_CONSOLE_OBSERVE_ONLY":"1"}), \
                mock.patch("exploration_mission._relay") as relay:
            scan_session(h,{"id":["S"],"tile_x":["-1"],"tile_y":["0"]})
            self.assertEqual(relay.call_args.args[2:4],("GET","/scan-session?id=S&tile_x=-1&tile_y=0"))
            scan_session(h,{"id":["S"],"view":["overview"]})
            self.assertEqual(relay.call_args.args[3],"/scan-session?id=S&view=overview")
            scan_session(h,{"id":["S"],"tile_x":["0"]})
            self.assertEqual(h.respond.call_args.args[0],400)
            scan_session(h,{},write=True)
            self.assertEqual(h.respond.call_args.args[0],403)
            h.json_request_body.assert_not_called()
            self.assertEqual(relay.call_count,2)

    def test_unspecified_site_is_observable_and_original_operation_is_preserved(self):
        h=mock.Mock();h.observer.environment="simulation"
        with mock.patch.dict(os.environ,{"EDGE_SURVEY_URL":""}):
            scan_session(h,{})
            self.assertEqual(h.respond.call_args.args[1]["sessions"],[])
        with mock.patch.dict(os.environ,{"EDGE_SURVEY_URL":"http://survey:8139","EDGE_CONSOLE_OBSERVE_ONLY":"0"}), \
                mock.patch("exploration_mission._relay") as relay:
            h.json_request_body.return_value=None
            scan_session(h,{},write=True)
            relay.assert_not_called()
            command=b'{"action":"end","scan_id":"a","operation_id":"original"}'
            h.json_request_body.return_value=command
            scan_session(h,{},write=True)
            self.assertEqual(relay.call_args.args[2:],("POST","/scan-session",command))
            h.json_request_body.return_value=b'{"action":"move"}'
            scan_session(h,{},write=True)
            self.assertEqual(h.respond.call_args.args[0],400)
            self.assertEqual(relay.call_count,1)
