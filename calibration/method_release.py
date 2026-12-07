"""Station client for an immutable calibration method advertised by the runtime directory."""
import re

from calibration.methods import Method
from edge_contracts.calibration_method import description_digest, unpack_response, validate_description
from edge_contracts.service_directory import ServiceSnapshot


def release_pin(registry, service, expected_binding=None, *, admit=False):
    if not isinstance(service, str) or not re.fullmatch(r"calibration\.method\.[a-z0-9][a-z0-9_.-]{0,43}", service):
        raise ValueError("invalid_calibration_method_service")
    directory = ServiceSnapshot(registry)
    if admit:
        directory.pin(service)
    return directory.pin(service, expected_binding)


class ReleaseMethod(Method):
    """Only declarative policy executes locally. Algorithm calls always go through the pinned service."""

    def __init__(self, record, registry, transport):
        description = validate_description(record["description"])
        if not re.fullmatch(r"[0-9a-f]{64}", record["binding"]):
            raise ValueError("invalid_method_release_binding")
        self.record = dict(record, description=description)
        self.description_sha256 = description_digest(description)
        self.registry = registry
        self.transport = transport
        spec = dict(description["method"], entrypoints={})
        if "score_view_geometry" in description["actions"]:
            spec["entrypoints"]["score_view_geometry"] = None
        super().__init__(spec, description["method_sha256"])

    @classmethod
    def discover(cls, registry, service, binding, transport):
        pin = release_pin(registry, service, binding, admit=True)
        envelope = transport(pin["endpoint"], {"schema_version": 1, "action": "describe", "arguments": {}}, timeout=4)
        result = validate_description(unpack_response(envelope))
        if result["method_sha256"] != envelope["method_sha256"]:
            raise ValueError("calibration_method_description_identity_mismatch")
        release_pin(registry, service, pin["binding"], admit=True)
        identity = {key: pin[key] for key in ("service", "binding", "plugin_id", "plugin_version")}
        return cls(dict(identity, description=result), registry, transport)

    def pin(self, *, admit=False):
        return release_pin(self.registry, self.record["service"], self.record["binding"], admit=admit)

    def invoke(self, action, arguments, *, timeout=9):
        if action not in self.record["description"]["actions"]:
            raise ValueError("calibration_method_action_unavailable:" + action)
        pin = self.pin()
        req = {"schema_version": 1, "action": action, "method_sha256": self.sha256,
               "expected_description_sha256": self.description_sha256, "arguments": arguments}
        result = unpack_response(self.transport(pin["endpoint"], req, timeout=timeout), self.sha256)
        self.pin()
        return result

    def call(self, role, *args):
        if role != "score_view_geometry" or len(args) != 1:
            raise ValueError("unknown_station_method_role:" + role)
        return self.invoke(role, {"planes": args[0]})
