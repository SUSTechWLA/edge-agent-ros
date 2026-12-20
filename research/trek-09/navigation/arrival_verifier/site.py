"""Compile an operator-approved map/entrance list. Never derive authority from a live map."""
import json
import math
from pathlib import Path
import re

from edge_contracts.duplex_retarget import NAVIGATION, places_from_catalog
from edge_contracts.scene_graph import validate_entity_binding
from edge_contracts.service_directory import MAX_CONFIG_BYTES, ServiceSnapshot
from edge_contracts.skill_catalog import distinct_object
from edge_contracts.skill_workflow import canonical_digest
from edge_contracts.trace_content import encoded

ID, VERSION, SERVICE = "patrol-arrival", "1.0.0", "verify.arrival"
PORT = 8149


def read_json(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("site.file_too_large")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=distinct_object)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def vector(values, n=2):
    if type(values) is not list or len(values) != n or not all(map(number, values)):
        raise ValueError("arrival.invalid_vector")
    return values


def entity_binding(site, place):
    ref = site["map_ref"]
    return validate_entity_binding(dict(label=place, map_id=ref["id"], map_revision=ref["revision"],
                                        entity_id=site["places"][place]["entity_id"]))


def artifacts(site, *, port=PORT):
    if (type(site) is not dict or set(site) != {"schema_version", "map_ref", "places"}
            or type(site["schema_version"]) is not int or site["schema_version"] != 1):
        raise ValueError("site.schema")
    ref, places = site["map_ref"], site["places"]
    if (type(ref) is not dict or set(ref) != {"id", "revision", "digest", "frame"}
            or any(type(v) is not str for v in ref.values())
            or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", ref["id"])
            or not re.fullmatch("[A-Za-z0-9_./-]{1,128}", ref["frame"])
            or not re.fullmatch("[a-f0-9]{64}", ref["revision"])
            or ref["digest"] != ref["revision"] or ref["digest"] == "0"*64
            or type(places) is not dict or len(places) < 2):
        raise ValueError("site.map_or_places")
    ids = set()
    for label, station in places.items():
        if (type(station) is not dict or set(station) != {"entity_id", "entrance"}
                or not isinstance(station["entity_id"], str)
                or station["entity_id"] in ids):
            raise ValueError("site.entity")
        entity_binding(site, label)
        ids.add(station["entity_id"])
        vector(station["entrance"], 3)
    digest = canonical_digest(site)
    catalog = dict(revision=digest, entities={"patrol": {p: p for p in places}},
                   parameters={NAVIGATION: {"place": {"entity": "patrol"}}})
    places_from_catalog(catalog)
    manifest = dict(schema_version=1, id=ID, version=VERSION, provides=[SERVICE], requires=[],
                    endpoint=f"http://127.0.0.1:{port}/verify/{digest}")
    return {"site.json": site, "catalog.json": catalog, f"{ID}.json": manifest}


def prepare(source, target, runtime):
    """Stage a new immutable runtime directory. Never alter the installed service set."""
    runtime = Path(runtime)
    old = ServiceSnapshot(runtime, observing=True)
    if not old.directory_present or old.invalid or old.problems or SERVICE in old.owners or ID in old.entries:
        raise ValueError("site.runtime_conflict")
    files = artifacts(read_json(source))
    content = {k: encoded(v) + b"\n" for k, v in files.items()}
    content["runtime/"+ID+".json"] = content.pop(ID+".json")
    for key in old.entries:
        name = key + ".json"
        with (runtime / name).open("rb") as stream:
            content["runtime/"+name] = stream.read(MAX_CONFIG_BYTES+1)
    if max(map(len, content.values())) > MAX_CONFIG_BYTES:
        raise ValueError("site.file_too_large")
    target = Path(target)
    target.mkdir(exist_ok=False)
    (target / "runtime").mkdir()
    for name, data in content.items():
        with (target / name).open("xb") as stream:
            stream.write(data)
    result = ServiceSnapshot(target / "runtime", observing=True)
    if (result.invalid or result.problems
            or any(result.bindings.get(k) != v for k, v in old.bindings.items())
            or any(result.entries.get(k) != v for k, v in old.entries.items())):
        raise ValueError("site.runtime_changed")
    result.pin(SERVICE)
    return files["catalog.json"]["revision"]
