"""Register stationary indoor visual evidence and check one directed floor-survey segment."""
from dataclasses import dataclass
from hashlib import sha256
import json
import math

import cv2
import numpy as np

from edge_contracts.occupancy import finite
from edge_contracts.spatial_facts import rotation

VERSION = "1.0.2"
NS = 10**9
TTL = 90 * NS
IDENTITY = ("task_id","robot_id","calibration_id","frame","epoch_ns","pose_source","map_source")
FIELDS = {*IDENTITY,"schema_version","operation_id","pose_stamp_ns","grid_stamp_ns","pose_xy","goal_xy",
          "path_xy","path_sha256","footprint_radius_m"}


def digest(value):
    return sha256(json.dumps(value,allow_nan=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def check_request(request):
    def xy(point):
        return isinstance(point,list) and len(point) == 2 and all(finite(v) and abs(v) < 10000 for v in point)
    if not isinstance(request,dict) or set(request) != FIELDS or type(request["schema_version"]) is not int or request["schema_version"] != 1:
        raise ValueError("invalid_scope_request")
    if not all(isinstance(request[k],str) and 0 < len(request[k]) <= 200 and request[k].isprintable() for k in (*IDENTITY[:4],"operation_id","pose_source","map_source")):
        raise ValueError("invalid_scope_identity")
    path = request["path_xy"]
    if (not all(type(request[k]) is int and 0 < request[k] < 2**63 for k in ("epoch_ns","pose_stamp_ns","grid_stamp_ns"))
            or not all(xy(request[k]) for k in ("pose_xy","goal_xy")) or path != [request["pose_xy"],request["goal_xy"]]
            or request["path_sha256"] != digest(path) or not finite(request["footprint_radius_m"])
            or not .1 <= request["footprint_radius_m"] <= .8 or math.dist(*path) > 5):
        raise ValueError("invalid_scope_geometry")


def transform(t,q):
    return np.vstack([rotation(t,q), [0.,0.,0.,1.]])


@dataclass
class Capture:
    stamp: int
    pose: list
    world_cam: np.ndarray
    k: np.ndarray
    d: np.ndarray
    depth: np.ndarray
    jpeg: bytes
    metadata: dict
    scan: tuple
    signature: tuple

    def pixel(self, uv):
        h,w = self.depth.shape
        return np.rint(np.array(uv)*[(w-1)/1000,(h-1)/1000]).astype(int)

    def point(self, uv):
        u,v = self.pixel(uv)
        h,w = self.depth.shape
        if u < 2 or v < 2 or u+2 >= w or v+2 >= h:
            return None
        values = self.depth[v-2:v+3,u-2:u+3].ravel()
        usable = values[np.isfinite(values) & (values >= .18) & (values <= 6)]
        if len(usable) < 20 or np.ptp(np.percentile(usable,[10,90])) > .12:
            return None
        z = float(np.median(usable))
        ray = cv2.undistortPoints(np.array([[[float(u),float(v)]]]),self.k,self.d).ravel()
        return (self.world_cam @ [ray[0]*z,ray[1]*z,z,1.])[:3]

    def visible(self, points, mask):
        """Ground supported by this registered frame, with a local depth/semantic margin."""
        xyz = np.c_[points,np.full(len(points),self.metadata["ground_z"]),np.ones(len(points))]
        local = (xyz @ np.linalg.inv(self.world_cam).T)[:,:3].copy()
        usable = np.isfinite(local).all(axis=1) & (local[:,2] >= .18) & (local[:,2] <= 6)
        status = np.zeros(len(points),dtype=bool)
        indices = np.nonzero(usable)[0]
        if not len(indices):
            return status
        projected = cv2.projectPoints(local[indices],np.zeros(3),np.zeros(3),self.k,self.d)[0][:,0]
        h,w = self.depth.shape
        inside = np.isfinite(projected).all(axis=1) & (projected >= 2).all(axis=1) & (projected < [w-2,h-2]).all(axis=1)
        u,v = np.rint(projected[inside]).astype(int).T
        remaining = indices[inside]
        z = local[remaining,2]
        valid = mask[v,u] > 0
        for x,y in ((0,0),(-1,0),(1,0),(0,-1),(0,1)):
            valid &= np.abs(self.depth[v+y,u+x]-z) <= .055+.025*z
        status[remaining] = valid
        return status


def polygon_mask(capture,polygons,erode):
    mask = np.zeros(capture.depth.shape,dtype=np.uint8)
    for poly in polygons:
        points = np.array([capture.pixel(uv) for uv in poly],np.int32)
        if not cv2.isContourConvex(points):
            # Split concave predictions upstream or collect another view; reject self-intersections.
            if erode:
                continue
            points = cv2.convexHull(points)
        cv2.fillPoly(mask,[points],255)
    kernel = np.ones((5,5),np.uint8)
    return cv2.erode(mask,kernel) if erode else cv2.dilate(mask,kernel)


def _cross(a,b,c):
    ab,ac = b-a,c-a
    return ab[0]*ac[1]-ab[1]*ac[0]


def segment_distance(a,b,c,d):
    if _cross(a,b,c)*_cross(a,b,d) < 0 and _cross(c,d,a)*_cross(c,d,b) < 0:
        return 0.
    def point_segment(p,x,y):
        v = y-x
        t = np.clip(np.dot(p-x,v)/max(1e-12,np.dot(v,v)),0,1)
        return np.linalg.norm(p-x-t*v)
    return min(point_segment(p,x,y) for p,x,y in ((a,c,d),(b,c,d),(c,a,b),(d,a,b)))


def swept_points(start,end,radius):
    # Include a spatial margin of half a grid diagonal at the boundary.
    step = .035
    lo,hi = np.minimum(start,end)-radius-step,np.maximum(start,end)+radius+step
    x,y = np.meshgrid(np.arange(lo[0],hi[0]+step,step),np.arange(lo[1],hi[1]+step,step))
    points = np.c_[x.ravel(),y.ravel()]
    delta = end-start
    t = np.clip(((points-start)@delta)/max(1e-12,np.dot(delta,delta)),0,1)
    return points[np.linalg.norm(points-(start+t[:,None]*delta),axis=1) <= radius+step*.72]


class View:
    def __init__(self,capture,prediction,receipt):
        self.capture,self.scene = capture,prediction["scene"]
        self.public = polygon_mask(capture,prediction["public_floor"],True)
        self.room = polygon_mask(capture,prediction["room_entry"],False)
        self.lines,self.unresolved = [],False
        for entry in prediction["portals"]:
            points = [capture.point(uv) for uv in entry["jambs"]]
            if (entry["incomplete"] or len(points) != 2 or any(p is None for p in points)
                    or not .45 <= np.linalg.norm(points[0][:2]-points[1][:2]) <= 4
                    or abs(points[0][2]-points[1][2]) > .45):
                self.unresolved = True
            else:
                self.lines.append((points[0][:2],points[1][:2],entry["kind"]))
        self.sides = [capture.point(uv) for uv in prediction["passage_sides"]]
        self.receipt = receipt
        self.evidence = digest([capture.metadata,prediction,receipt])
        self.places = []
        for item in prediction["places"]:
            point = capture.point(item["pixel"])
            label = item["label"].strip()
            if point is None or item["confidence"] < .75 or not label or not label.isprintable():
                continue
            evidence = dict(capture=capture.metadata,model=receipt,pixel=item["pixel"],point_xyz=point.tolist())
            self.places.append(dict(frame=capture.metadata["frame"],source_id="indoor-scope/"+digest(label)[:12],
                                    source_kind="registered_d435_visual_landmark",label=label,pose=capture.pose,
                                    stamp_s=capture.stamp/NS,point=point[:2].tolist(),environment="indoor",
                                    confidence=item["confidence"],evidence_ref=digest(evidence),evidence=evidence))

    def near_continuity(self,start,end,radius,points):
        c = self.capture
        if self.scene != "public" or self.unresolved or len(self.sides) != 2 or any(s is None for s in self.sides):
            return np.zeros(len(points),bool)
        if not all(.08 < p[2]-c.metadata["ground_z"] < 2.3 for p in self.sides):
            return np.zeros(len(points),bool)
        delta = end-start
        length = np.linalg.norm(delta)
        if length < .005 or math.dist(c.pose[:2],start) > .05:
            return np.zeros(len(points),bool)
        forward = delta/length
        left = np.array([-forward[1],forward[0]])
        if np.dot(forward,[math.cos(c.pose[2]),math.sin(c.pose[2])]) < math.cos(math.radians(18)):
            return np.zeros(len(points),bool)
        local = np.array([s[:2]-start for s in self.sides])
        across,along = local @ left,local @ forward
        if not (min(across) < -radius-.12 and max(across) > radius+.12 and min(along) > .22
                and max(along) < 3.5 and abs(along[0]-along[1]) < 1.2):
            return np.zeros(len(points),bool)
        # Join the occupied footprint to a measured full-width PUBLIC cross section.
        # A finite scan must cover the forward near strip; unknown beams cannot support the join.
        amin,increment,ranges,offset_x = c.scan
        relative = math.atan2(forward[1],forward[0])-c.pose[2]
        for angle in np.linspace(-math.pi/3,math.pi/3,31):
            theta = math.atan2(math.sin(relative+angle),math.cos(relative+angle))
            idx = round((theta-amin)/increment)
            if not (0 <= idx < len(ranges) and math.isfinite(ranges[idx]) and ranges[idx] > radius+.60+abs(offset_x)):
                return np.zeros(len(points),bool)
        for distance in np.arange(radius+.18,radius+.61,.06):
            probes = np.array([start+forward*(distance+offset)+left*lateral for offset in (0,.06,.12)
                               for lateral in np.linspace(-radius-.035,radius+.035,21)])
            if c.visible(probes,self.public).all() and not c.visible(probes,self.room).any():
                longitudinal,lateral = (points-start)@forward,(points-start)@left
                return (longitudinal >= -.025) & (longitudinal <= distance+.12) & (np.abs(lateral) <= radius+.035)
        return np.zeros(len(points),bool)


def classify(request,views,boundary=None):
    start,end = np.array(request["path_xy"],dtype=float)
    radius = request["footprint_radius_m"]
    points = swept_points(start,end,radius)
    public = np.zeros(len(points),bool)
    for view in views:
        if view.unresolved:
            return "unknown","unregistered_doorway"
        for a,b,kind in view.lines:
            if segment_distance(start,end,a,b) <= radius+.10:
                if kind == "room" and boundary is not None:
                    boundary.update(room_boundary_xy=[a.tolist(),b.tolist()],room_boundary_ref=view.evidence)
                return ("room_entry" if kind == "room" else "unknown"),"path_intersects_doorway"
        if view.capture.visible(points,view.room).any():
            return "room_entry","room_floor_intersection"
        if view.scene == "public":
            public |= view.capture.visible(points,view.public)
            near = view.near_continuity(start,end,radius,points)
            if near.any():
                # Keep the footprint exemption fixed at the observed pose, including on retries.
                public |= np.linalg.norm(points-view.capture.pose[:2],axis=1) <= radius+.025
                public |= near
    if views and public.all() and any(v.scene == "public" for v in views):
        return "public","observed_public_passage"
    return "unknown","outside_observed_public_floor"
