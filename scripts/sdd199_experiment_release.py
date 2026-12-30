"""SDD-199 AC-RL2..4. Resolve an accepted simulator build at plan admission only.

The caller supplies approved builds in preference order and its existing plan
factory. This module cannot create containers, issue commands or run missions.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


def encode(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def checked(path, expected):
    require(path.resolve(strict=True) == path and path.is_file(), "indirect evidence")
    value = path.read_bytes()
    require(digest(value) == expected, "evidence changed: " + path.name)
    return value


def once(path, data):
    """Publish a complete file, never replace one already claimed by another planner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    require(path.parent.resolve() == path.parent, "indirect admission directory")
    handle, filename = tempfile.mkstemp(dir=path.parent)
    tmp = Path(filename)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, path)
    except FileExistsError:
        return False
    finally:
        tmp.unlink()
    return True


@dataclass(frozen=True)
class Release:
    build: Path
    receipt: Path
    receipt_sha256: str
    version: str
    stop_new: Path | None = None

    def verify(self, api):
        receipt = json.loads(checked(self.receipt, self.receipt_sha256))
        require(isinstance(receipt, dict) and receipt.get("passed") is True and
                receipt.get("eligible_for_promotion") is False and
                receipt.get("real_dispatches") == 0 and receipt.get("full_park") is None and
                receipt.get("version") == self.version and receipt.get("build") == self.build.name,
                "not accepted for local diagnostics")
        source = json.loads(checked(self.build / "identity.json", receipt["identity"]))
        tree = Path(source["tree"])
        require(tree.resolve(strict=True) == tree and source["provider"] == self.version and
                source["image"] == api["sim"].IMAGE and source["tree_sha256"] == receipt["tree"] and
                source["bridge"] == str(self.build / "bridge.so") and
                source["bridge_sha256"] == receipt["bridge_sha256"] and
                api["provider"](tree) == self.version, "wrong simulator or provider")
        checked(self.build / "sources.sha256", receipt["tree"])
        checked(self.build / "bridge.so", receipt["bridge_sha256"])
        evidence = receipt["evidence"]
        require(isinstance(evidence, dict) and evidence, "missing validation")
        for relative, pin in evidence.items():
            path = self.receipt.parent / relative
            require(path.resolve(strict=True).is_relative_to(self.receipt.parent), "outside evidence")
            checked(path, pin)
        try:
            api["verify"]({"plan": source})
        except SystemExit as exc:
            raise ValueError("frozen source or library mismatch") from exc
        return source, receipt["identity"]

    def accepting(self):
        return not os.path.lexists(self.stop_new or self.build / "draining")


class ExperimentPlans:
    version = "1.0.0"

    def __init__(self, folder, releases, api, factory):
        self.folder = Path(folder).absolute()
        self._releases = releases if callable(releases) else tuple(releases)
        self.api = api
        self.factory = factory

    def releases(self):
        # A new snapshot for each operation, even in a long-lived planner.
        entries = tuple(self._releases()) if callable(self._releases) else self._releases
        require(entries and len({r.version for r in entries}) == len(entries),
                "empty or ambiguous release list")
        return entries

    def _path(self, run):
        require(isinstance(run, str) and re.fullmatch(r"k73-[a-z0-9][a-z0-9-]{1,42}", run),
                "invalid experiment identity")
        return self.folder / (run + ".json")

    def _make(self, request, release, excluded, verified):
        identity, pin = verified
        plan = self.factory(request, identity)
        require(plan["run"] == request["run"] and plan["tree"] == identity["tree"] and
                plan["bridge"] == plan["binds"]["edge"]["/bridge.so"] == identity["bridge"] and
                plan["bridge_sha256"] == identity["bridge_sha256"] and
                plan["env"]["edge"]["SDD198_DIAGNOSTIC_ONLY"] == "1" and
                plan["env"]["edge"]["SDD199_MISSION_RESILIENCE"] == "1" and
                plan["cohort"] == "diagnostic" and plan["eligible_for_promotion"] is False and
                plan["heldout"] is False, "incompatible simulation plan")
        plan.update(provider=release.version, build=release.build.name,
                    identity_sha256=pin, accept_sha256=release.receipt_sha256,
                    simulation_image=identity["image"], tree_sha256=identity["tree_sha256"],
                    freeze_launcher_sha256=identity["launcher_sha256"],
                    release_selector=self.version, skipped_builds=excluded)
        return plan

    def verify(self, request, expected=None):
        """Check the original binding against the admission owner's saved plan, never reselect."""
        path = self._path(request["run"])
        require(path.resolve(strict=True) == path, "indirect registration")
        raw = path.read_bytes()
        stored = json.loads(raw)
        require(encode(stored) == raw and encode(stored["request"]) == encode(request),
                "operation already bound to different inputs")
        plan = stored["plan"]
        require(stored["plan_sha256"] == digest(encode(plan)), "damaged registration")
        if expected is not None:
            require(encode(expected) == encode(plan), "registered plan mismatch")
        for release in self.releases():
            if release.receipt_sha256 == plan["accept_sha256"]:
                actual = self._make(request, release, plan["skipped_builds"], release.verify(self.api))
                require(encode(actual) == encode(plan), "pinned plan changed")
                return plan
        raise ValueError("pinned release not available")

    def resolve(self, request, *, bind=False):
        path = self._path(request["run"])
        if os.path.lexists(path):
            return self.verify(request)
        skipped = []
        for release in self.releases():
            if not release.accepting():
                skipped.append([release.version, "draining"])
                continue
            try:
                verified = release.verify(self.api)
            except (OSError, ValueError, TypeError, KeyError) as error:
                skipped.append([release.version, type(error).__name__])
                continue
            plan = self._make(request, release, skipped, verified)
            if not release.accepting():
                skipped.append([release.version, "draining"])
                continue
            if not bind:
                return plan
            row = dict(request=request, plan=plan, plan_sha256=digest(encode(plan)))
            if once(path, encode(row)):
                return plan
            return self.verify(request)
        raise ValueError("no verified diagnostic build: " + str(skipped))
