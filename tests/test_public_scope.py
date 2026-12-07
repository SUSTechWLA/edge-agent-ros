"""Synthetic registration, visible-room boundaries and stationary model-consumer regressions."""
from pathlib import Path
import math
import sys
import tempfile
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
else:
    from exploration.public_scope import Capture,NS,View,check_request,classify,digest
    from exploration.public_scope_service import Station
    from exploration.survey_semantic import assess_semantics


def request(goal=(1.,0.)):
    path = [[0.,0.],list(goal)]
    return dict(schema_version=1,task_id="survey",operation_id="survey/leg/1",robot_id="rover",
                calibration_id="cal.rev.test",frame="explore_odom",epoch_ns=NS,pose_source="ab"*16,map_source="cd"*16,
                pose_stamp_ns=4*NS,grid_stamp_ns=4*NS,pose_xy=path[0],goal_xy=path[1],path_xy=path,
                path_sha256=digest(path),footprint_radius_m=.28)


def fixture():
    k = np.array([[120.,0,160],[0,120.,120],[0,0,1.]])
    world_cam = np.array([[0.,0.,1.,0.],[-1.,0.,0.,0.],[0.,-1.,0.,.38],[0.,0.,0.,1.]])
    v = np.maximum(np.arange(240)[:,None]-120,.01)
    z = np.tile((.38*120/v).astype(np.float32),(1,320))
    # Two wall pixels on opposing boundaries, visibly on solid surfaces; not on the floor or a doorway.
    c = Capture(4*NS,[0.,0.,0.],world_cam,k,np.zeros(5),z,b"",{"frame":"explore_odom","ground_z":0.,"image_sha256":"e"*64},
                (-math.pi,math.pi/180,[4.]*360,.08),(20,)*96)
    p = dict(scene="public",public_floor=[[[0,521],[1000,521],[1000,1000],[0,1000]]],room_entry=[],portals=[],
             passage_sides=[[244,440],[756,440]],places=[dict(label="北侧服务台",pixel=[244,440],confidence=.9)])
    for uv in p["passage_sides"]:
        u,v = c.pixel(uv)
        z[v-3:v+4,u-3:u+4] = 1.5
    return c,p


@unittest.skipIf(cv2 is None,"ROS vision image supplies OpenCV and NumPy")
class Scope(unittest.TestCase):
    def test_direct_public_corridor_and_side_back_unknown(self):
        c,p = fixture()
        view = View(c,p,{"call_id":"a"})
        self.assertEqual(classify(request(),[view]),("public","observed_public_passage"))
        self.assertEqual(classify(request((-1.,0.)),[view])[0],"unknown")
        self.assertEqual(classify(request((0.,.85)),[view])[0],"unknown")
        c.scan = (c.scan[0],c.scan[1],[math.nan]*360,.08)
        self.assertEqual(classify(request(),[view])[0],"unknown")

    def test_door_line_room_unknown_and_stale_path_hash(self):
        c,p = fixture()
        for uv in ([336,465],[664,465]):
            u,v = c.pixel(uv)
            c.depth[v-3:v+4,u-3:u+4] = .75
        entry = dict(kind="room",incomplete=False,jambs=[[336,465],[664,465]])
        p["portals"] = [entry]
        boundary = {}
        v = View(c,p,{})
        self.assertEqual(classify(request(),[v],boundary),("room_entry","path_intersects_doorway"))
        self.assertEqual(boundary["room_boundary_ref"],v.evidence)
        self.assertTrue(np.allclose(boundary["room_boundary_xy"],[[.75,.33125],[.75,-.325]],atol=.01))
        entry["kind"] = "unknown"
        boundary = {}
        self.assertEqual(classify(request(),[View(c,p,{})],boundary)[0],"unknown")
        self.assertFalse(boundary)
        entry["incomplete"] = True
        self.assertEqual(classify(request(),[View(c,p,{})])[1],"unregistered_doorway")
        p.update(portals=[],room_entry=[[[0,630],[1000,630],[1000,950],[0,950]]])
        boundary = {}
        self.assertEqual(classify(request(),[View(c,p,{})],boundary),("room_entry","room_floor_intersection"))
        self.assertFalse(boundary)
        with self.assertRaises(ValueError):
            check_request(dict(request(),path_sha256="1"*64))

    def test_only_consistent_two_distinct_registered_views_can_confirm_landmark(self):
        c,p = fixture()
        row = View(c,p,{"call_id":"first"}).places[0]
        grid = dict(frame="explore_odom",width=80,height=80,resolution=.1,origin=[-4.,-4.,0.],cells=[0]*6400)
        def state(observations):
            return assess_semantics(dict(grid=grid,frame=grid["frame"],map_id="floor",pose=[0.,0.],observations=observations))["candidates"][0]["state"]
        self.assertEqual(state([row,row]),"proposed")
        c2,p2 = fixture()
        c2.stamp += NS
        c2.pose = [.21,0.,0.]
        c2.world_cam[0,3] += .21
        # Keep the same physical landmark at x=1.5; the next camera is 21 cm closer.
        xyz = np.r_[row["point"],row["evidence"]["point_xyz"][2],1.]
        camera = (np.linalg.inv(c2.world_cam)@xyz)[:3]
        u,v = cv2.projectPoints(camera.reshape(1,3),np.zeros(3),np.zeros(3),c2.k,c2.d)[0].ravel()
        uv = [round(u*1000/319),round(v*1000/239)]
        x,y = c2.pixel(uv)
        c2.depth[y-3:y+4,x-3:x+4] = camera[2]
        p2["places"][0]["pixel"] = uv
        other = View(c2,p2,{"call_id":"second"}).places[0]
        self.assertLess(math.dist(row["point"],other["point"]),.025)
        self.assertEqual(state([row,other]),"confirmed")

    def test_async_cache_source_change_and_outage(self):
        c,p = fixture()
        calls,places = [],[]
        snap = dict(now=4*NS,stamp=4*NS,pose=c.pose,gids={"pose":"source"},signature=c.signature,capture=lambda:c)
        class Observer:
            def snapshot(self,body):
                if body["pose_source"] != request()["pose_source"]:
                    raise ValueError("scene_identity_changed")
                return snap
            def publish(self,row):
                places.append(row)
        def model(capture):
            calls.append(capture.stamp)
            return p,{"call_id":"test"}
        def wait(station):
            for _ in range(200):
                if not station.running:
                    return
                time.sleep(.005)
            self.fail("still pending")
        with tempfile.TemporaryDirectory() as directory:
            station = Station(Observer(),model,"a"*64,directory)
            self.assertEqual(station.scope(request())["reason"],"visual_observation_pending")
            wait(station)
            first = station.scope(request())
            self.assertEqual(first["decision"],"public")
            self.assertEqual(len(list(Path(directory).rglob("*.json"))),1)
            self.assertEqual(station.scope(request((.8,0)))["decision"],"public")
            self.assertEqual(len(calls),1)
            self.assertEqual(len(places),1)
            # A changing timestamp or pose cannot turn an identical camera image into another actual view.
            station.calls.clear()
            snap["signature"] = (65,)*96
            self.assertEqual(station.scope(request())["reason"],"visual_observation_pending")
            wait(station)
            snap["signature"] = c.signature
            self.assertEqual(station.scope(request())["decision"],"public")
            self.assertEqual(len(places),1)
            self.assertEqual(station.scope(dict(request(),pose_source="changed"))["decision"],"unknown")
            self.assertLessEqual(first["valid_until_ns"],c.stamp+90*NS)
            def offline(_):
                raise OSError("offline")
            broken = Station(Observer(),offline,"b"*64)
            broken.scope(request())
            wait(broken)
            self.assertEqual(broken.scope(request())["reason"],"visual_model_unavailable")


if __name__ == "__main__":
    unittest.main()
