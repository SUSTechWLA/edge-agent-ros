"""SDD-006 read-only Service. Independent map and Core reads, no motion transport."""
from http.client import HTTPConnection, HTTPException
import math
import re
import time
from urllib.parse import quote

from edge_contracts.gnss_enu import SE2Transform
from edge_contracts.skill_workflow import canonical_digest
from navigation.verifier_http import Handler, MAX_BODY, Server, payload
from .site import ID, NAVIGATION, PORT, SERVICE, VERSION, artifacts, entity_binding, number, vector

IDENTITY = dict(service=SERVICE, plugin_id=ID, plugin_version=VERSION)
MAX_MAP = 4 * 1024 * 1024
RADIUS_M = .085


class Conflict(Exception):
    """Observed counterevidence. Missing or unreadable observations remain unknown."""


def require(condition, code):
    if not condition:
        raise Conflict(code)


def local_read(port, path, limit, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    connection = HTTPConnection("127.0.0.1", port, timeout=min(.65, remaining))
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise OSError("source unavailable")
        raw = bytearray()
        while True:
            if len(raw) > limit or time.monotonic() > deadline:
                raise OSError("source exceeded budget")
            chunk = response.read1(min(65536, limit + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
        result = payload(raw)
        if time.monotonic() > deadline:
            raise TimeoutError()
        return result
    finally:
        connection.close()


def check_entry(site, place, source):
    expected = site["places"].get(place)
    require(expected is not None, "station_not_registered")
    mission = source["mission"]
    require(source["schema"] == "edge.arrival_view.v1" and not source.get("projection", {}).get("stale")
            and not mission.get("projection", {}).get("stale")
            and mission["kind"] in ("map_import", "survey") and mission["status"] == "SUCCEEDED"
            and mission["map_ref"] == site["map_ref"], "publication_changed")
    matches = [m for m in mission["markers"] if m["entity_id"] == expected["entity_id"]
               or m["label"].casefold() == place.casefold()
               or any(alias.casefold() == place.casefold() for alias in m.get("aliases", []))]
    require(len(matches) == 1, "ambiguous_station")
    mark = matches[0]
    require(mark["entity_id"] == expected["entity_id"] and mark["label"] == place
            and mark["status"] == "confirmed" and vector(mark["entrance"], 3) == expected["entrance"],
            "entrance_changed")
    return expected


def tool_row(request):
    task, op = request["task_id"], request["operation_id"]
    require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", task)
            and isinstance(request["trace_id"], str) and request["trace_id"]
            and request["tool"] == NAVIGATION and set(request["arguments"]) == {"place"}
            and request["outcomes"] == {"arrival": "observed_xy"} and request["dependencies"] == {}
            and number(request["started_at"]) and request["started_at"] > 0, "task_identity")
    key, _, stage = op.rpartition("/step/")
    require(key == task and re.fullmatch(r"[1-9]|1[0-6]", stage), "operation_identity")
    return task if stage == "1" else f"{task}.step.{stage}"


def check_stop(request, evidence, motion):
    stop = evidence["stop_witness"]
    require(stop["source"] == "edge.gateway" and stop["verified"] is True and stop["core_state"] == "SUCCEEDED"
            and stop["operation_id"] == motion and stop["gateway_operation_id"] == motion + "/waypoint/1"
            and stop["task_id"] == request["task_id"] and stop["tool_operation_id"] == request["operation_id"]
            and isinstance(stop["event_id"], str) and stop["event_id"]
            and stop["event_id"] == evidence["arrival"]["stop_event_id"], "stop_identity")
    require(type(stop["quiet_samples"]) is int and stop["quiet_samples"] >= 3
            and all(number(stop[k]) and stop[k] >= 240 for k in ("quiet_acquisition_ms", "quiet_arrival_ms"))
            and number(stop["last_linear_mps"]) and abs(stop["last_linear_mps"]) <= .02
            and number(stop["last_angular_rad_s"]) and abs(stop["last_angular_rad_s"]) <= .04, "not_settled")
    arrival = evidence["arrival"]
    require(isinstance(stop["stamp_ns"], str) and stop["stamp_ns"].isdecimal()
            and all(type(arrival[k]) is int for k in ("after_ns", "pose_stamp_ns", "observation_ns"))
            and 0 < int(stop["stamp_ns"]) <= arrival["after_ns"]
            < min(arrival["pose_stamp_ns"], arrival["observation_ns"]), "stale_observation")


def check_observation(site, request, row_id, row, station):
    ev, place = request["evidence"], request["arguments"]["place"]
    require(row["task_id"] == request["task_id"] == row["trace"]["task_id"]
            and row["id"] == row_id and row["trace"]["trace_id"] == request["trace_id"]
            and row["trace"]["parent_event_id"] and row["operation_id"] == request["operation_id"]
            and row["target"] == place and row["kind"] == "navigate" and row["status"] == "SUCCEEDED"
            and row["phase"] == "ARRIVED" and number(row["created"]) and row["created"] >= request["started_at"]
            and canonical_digest(row["evidence"]) == canonical_digest(ev), "survey_receipt_mismatch")
    motion = ev["motion_operation_id"]
    a, destination = ev["arrival"], ev["destination"]
    require(ev["motion_dispatched"] is True and type(row["sequence"]) is int and row["sequence"] > 0
            and motion == f"{row_id}/leg/{row['sequence']}" == a["operation_id"]
            and not ev.get("tour_stops") and type(a["stop_index"]) is int and a["stop_index"] == 0,
            "motion_identity")
    check_stop(request, ev, motion)
    goal = station["entrance"][:2]
    require(row["map_ref"] == ev["map_ref"] == a["map_ref"] == site["map_ref"]
            and row["entity_binding"] == ev["entity_binding"] == entity_binding(site, place)
            and destination["state"] == "resolved" and destination["name"] == place
            and a["entity_id"] == station["entity_id"] == destination["entity_id"]
            and vector(destination["entrance_pose"], 3) == station["entrance"]
            and vector(ev["goal"]) == goal == vector(a["target_xy"]), "wrong_station")
    pose = ev["final_pose"]
    transform = vector(a["t_map_odom"], 3)
    require(a["basis"] in ("registered_map", "structural_rescan", "local_frame")
            and (a["basis"] != "local_frame" or
                 (transform == [0., 0., 0.] and pose["frame"] == site["map_ref"]["frame"]))
            and transform == vector(ev["t_map_odom"], 3) and a["inside"] is True and a["radius_m"] == RADIUS_M
            and number(pose["speed"]) and abs(pose["speed"]) <= .02
            and number(pose["yaw_rate"]) and abs(pose["yaw_rate"]) <= .05, "pose_invalid")
    odom = vector(ev["odom_observed_xy"])
    transform = SE2Transform.from_list(transform)
    projected = transform.apply_point(odom)
    residual = math.dist(projected, goal)
    require(vector([pose["x"], pose["y"]]) == odom and residual <= RADIUS_M
            and vector(ev["observed_xy"]) == vector(a["observed_map_xy"])
            and math.dist(projected, ev["observed_xy"]) < 1e-6
            and number(a["residual_m"]) and abs(a["residual_m"] - residual) < 1e-6,
            "reprojection_mismatch")
    return motion, transform, residual


class Verifier:
    def __init__(self, site, *, survey_port=8139, core_port=8129, port=PORT):
        files = artifacts(site, port=port)
        self.digest = files["catalog.json"]["revision"]
        self.path = "/verify/" + self.digest
        self.binding = canonical_digest([files[f"{ID}.json"], {}])
        self.site, self.survey_port, self.core_port = site, survey_port, core_port

    def reply(self, request):
        if any(request.get(k) != v for k, v in IDENTITY.items()):
            raise ValueError("wrong provider")
        preflight = "schema" in request
        if preflight:
            if (set(request) != set(IDENTITY) | {"binding", "schema", "place"}
                    or request["schema"] != "edge.patrol_preflight.v1" or request["binding"] != self.binding
                    or not isinstance(request["place"], str)):
                raise ValueError("wrong preflight")
            place = request["place"]
        else:
            if set(request) != set(IDENTITY) | {"operation_id", "task_id", "trace_id", "tool", "arguments",
                                               "started_at", "dependencies", "evidence", "outcomes"}:
                raise ValueError("wrong receipt")
            place = request["arguments"]["place"]
        deadline = time.monotonic() + 1.6
        proof = {"site_sha256": self.digest}
        try:
            publication = local_read(self.survey_port, "/status?view=arrival", MAX_MAP, deadline)
            station = check_entry(self.site, place, publication)
            if preflight:
                health = local_read(self.core_port, "/v1/health", MAX_BODY, deadline)
                require(health["status"] == "ok" and health["node"] == "edge_core"
                        and health["odom_fresh"] is True and health["owner"] is None, "core_not_ready")
            else:
                row_id = tool_row(request)
                status = local_read(self.survey_port, "/status?view=arrival&task_id=" + quote(row_id), MAX_MAP, deadline)
                if status["schema"] != "edge.arrival_view.v1" or status.get("projection", {}).get("stale"):
                    raise OSError("stale survey")
                motion, transform, residual = check_observation(self.site, request, row_id, status["mission"], station)
                result = local_read(self.core_port, "/v1/missions/" + quote(motion, safe=""), MAX_BODY, deadline)
                if result["found"] is not True or result["state"] in ("RUNNING", "RECOVERY_REQUIRED"):
                    raise OSError("mission unavailable")
                require(result["state"] == "SUCCEEDED" and type(result["verified_count"]) is int
                        and result["verified_count"] == 1 and type(result["points"]) is list
                        and len(result["points"]) == 1, "core_not_complete")
                point = transform.apply_point(vector(result["points"][0]))
                core_error = math.dist(point, station["entrance"][:2])
                require(core_error <= RADIUS_M, "core_outside_station")
                proof.update(motion_operation_id=motion, stop_event_id=request["evidence"]["stop_witness"]["event_id"],
                             entity_id=station["entity_id"], core_residual_m=core_error, residual_m=residual)
            if time.monotonic() > deadline:
                raise TimeoutError()
            verdict = "pass"
        except Conflict as exc:
            verdict, proof["reason"] = "fail", str(exc)
        except (OSError, HTTPException, TypeError, ValueError, IndexError, KeyError, AttributeError,
                OverflowError, RecursionError):
            verdict, proof["reason"] = "unknown", "source_unavailable_or_incomplete"
        if preflight:
            facts = dict(ready=verdict == "pass", place=place)
            if facts["ready"]:
                facts["entity_binding"] = entity_binding(self.site, place)
            return dict(request_sha256=canonical_digest(request), facts=facts)
        return dict(IDENTITY, operation_id=request["operation_id"], verdict=verdict, evidence=proof)
