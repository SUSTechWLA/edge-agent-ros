"""Operation-scoped, bounded acquisition adapter for SDD-102's verified witness consumer."""
from collections import deque
from copy import deepcopy
import threading


class ActionObservationBuffer:
    """Bind once to the accepted action. Feed only a trusted, action-attributed acquisition stream.

    The owner supplies the same clock that produced the sensor/header and action-result timestamps.
    A second action gets its own buffer. Reconnection requires recovering the original UUID from
    the downstream action owner. A bare command or a receive-time stamp cannot establish provenance.
    """

    def __init__(self, source_id, clock_id, now_ns):
        self._source_id, self._clock_id, self._now_ns = source_id, clock_id, now_ns
        self._binding = None
        self._samples = deque(maxlen=3)
        self._packets = {}
        self._accepted = None
        self._result = None
        self._lock = threading.Lock()

    def clock(self):
        return self._source_id, self._clock_id, self._now_ns()

    def bind_action(self, action_uuid, operation_id, binding_digest):
        if not all(isinstance(item, str) and item for item in (action_uuid, operation_id, binding_digest)):
            raise ValueError("action_binding_required")
        binding = dict(action_uuid=action_uuid, operation_id=operation_id, binding_digest=binding_digest,
                       source_id=self._source_id, clock_id=self._clock_id)
        with self._lock:
            if self._binding is not None and self._binding != binding:
                raise ValueError("immutable_action_binding")
            self._binding = binding

    def _check_callback(self, action_uuid, clock_id, stamp_ns):
        if not self._binding or self._binding["action_uuid"] != action_uuid or clock_id != self._clock_id:
            raise ValueError("action_or_clock_mismatch")
        if type(stamp_ns) is not int or not 0 < stamp_ns <= self._now_ns():
            raise ValueError("invalid_acquisition_stamp")

    def observe(self, action_uuid, clock_id, stamp_ns, xy, speed_mps, *, angular_rad_s, frame_id):
        with self._lock:
            self._check_callback(action_uuid, clock_id, stamp_ns)
            if self._samples and stamp_ns <= self._samples[-1]["stamp_ns"]:
                raise ValueError("nonmonotonic_acquisition")
            self._samples.append(dict(stamp_ns=stamp_ns, xy=list(xy), speed_mps=speed_mps,
                                      angular_rad_s=angular_rad_s, frame_id=frame_id))

    def observe_action_result(self, action_uuid, clock_id, stamp_ns, receipt_id, status):
        with self._lock:
            self._check_callback(action_uuid, clock_id, stamp_ns)
            if status not in ("SUCCEEDED", "CANCELED", "ABORTED"):
                raise ValueError("original_action_terminal_required")
            result = dict(self._binding, receipt_id=receipt_id, status=status, stamp_ns=stamp_ns)
            if self._result is not None and self._result != result:
                raise ValueError("immutable_action_result")
            self._result = result

    def observe_action_accepted(self, action_uuid, clock_id, stamp_ns, receipt_id):
        with self._lock:
            self._check_callback(action_uuid, clock_id, stamp_ns)
            accepted = dict(self._binding, receipt_id=receipt_id, status="ACCEPTED", stamp_ns=stamp_ns)
            if self._accepted is not None and self._accepted != accepted:
                raise ValueError("immutable_action_acceptance")
            self._accepted = accepted

    def action_acceptance(self, receipt_id):
        with self._lock:
            if not self._accepted or self._accepted["receipt_id"] != receipt_id:
                raise ValueError("unknown_action_acceptance")
            return dict(self._accepted)

    def action_result(self, receipt_id):
        with self._lock:
            if not self._result or self._result["receipt_id"] != receipt_id:
                raise ValueError("unknown_action_result")
            return dict(self._result)

    def seal(self, witness_id, phase):
        """Freeze three acquired samples. The authority checks their actual age and phase floor."""
        if phase not in ("arrival", "stop"):
            raise ValueError("invalid_observation_phase")
        with self._lock:
            if witness_id in self._packets:
                if self._packets[witness_id]["phase"] != phase:
                    raise ValueError("witness_purpose_mismatch")
                return
            if len(self._samples) != 3:
                raise ValueError("three_stationary_observations_required")
            if len(self._packets) >= 16:
                raise ValueError("observation_buffer_full")
            self._packets[witness_id] = dict(self._binding, witness_id=witness_id, phase=phase,
                                             samples=deepcopy(list(self._samples)))

    def witness(self, witness_id):
        with self._lock:
            if witness_id not in self._packets:
                raise ValueError("unknown_witness")
            return deepcopy(self._packets[witness_id])
