"""Co-located in-process & HTTP provider transport adapter for Survey (SDD-095).

Separated from ``exploration.survey_session`` so ``Survey`` remains the single task-state owner
while provider transport, descriptor-identity pinning, and bounded semaphore execution live in a
dedicated zero-``rclpy`` transport module.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from threading import BoundedSemaphore, Event, Thread
import time
from urllib.request import Request, urlopen

from edge_contracts.service_directory import ServiceSnapshot

_INPROCESS_ENDPOINTS: dict = {}


def snapshot_directory_pins(directory) -> dict[str, tuple[str, str, str]]:
    by_url: dict[str, tuple[str, str, str]] = {}
    if not directory:
        return by_url
    try:
        snap = ServiceSnapshot(Path(directory))
    except Exception:
        return by_url
    for svc_name in snap.owners:
        try:
            pin = snap.pin(svc_name)
        except Exception:
            continue
        ep = pin.get("endpoint")
        if isinstance(ep, str) and ep:
            by_url[ep] = (str(pin["plugin_id"]), str(pin["plugin_version"]), str(pin["binding"]))
    return by_url


def register_inprocess_endpoints(
    base_url,
    endpoints,
    *,
    plugin_id=None,
    plugin_version=None,
    binding=None,
    directory=None,
):
    """Register co-located provider callables bound to descriptor identity so version handoffs never call stale code."""
    prefix = str(base_url).rstrip("/")
    dir_pins = snapshot_directory_pins(directory)
    explicit_identity = (
        (str(plugin_id), str(plugin_version), str(binding or ""))
        if plugin_id is not None and plugin_version is not None
        else None
    )
    for path, handler in dict(endpoints).items():
        full_url = f"{prefix}/{str(path).lstrip('/')}"
        _INPROCESS_ENDPOINTS[full_url] = {
            "handler": handler,
            "bound_identity": explicit_identity or dir_pins.get(full_url),
            "slots": BoundedSemaphore(1),
        }


def clear_inprocess_endpoints():
    """Clear co-located in-process provider endpoint table."""
    _INPROCESS_ENDPOINTS.clear()


def invoke_inprocess_bounded(entry, call_body: dict, timeout: float | None):
    handler = entry["handler"]
    if timeout is None or not (isinstance(timeout, (int, float)) and math.isfinite(timeout) and timeout > 0):
        raise ValueError("inprocess_provider_invalid_timeout")
    deadline = time.monotonic() + timeout
    slots = entry["slots"]
    if not slots.acquire(timeout=min(float(timeout), 0.5)):
        raise TimeoutError("inprocess_provider_pool_saturated")
    outcome: dict = {}
    done = Event()

    def _run():
        try:
            outcome["value"] = handler(call_body)
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc
        finally:
            done.set()
            slots.release()

    worker = Thread(target=_run, name="edge-inproc-call", daemon=True)
    worker.start()
    if not done.wait(timeout=max(0.0, deadline - time.monotonic())):
        raise TimeoutError(f"inprocess_provider_timeout ({timeout}s)")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def resolve_inprocess_handler(url: str, *, expected_pin: dict | None = None):
    if os.getenv("EDGE_DISABLE_INPROCESS_PROVIDERS") == "1":
        return None
    entry = _INPROCESS_ENDPOINTS.get(url)
    if not isinstance(entry, dict) or not callable(entry.get("handler")):
        return None
    if expected_pin is not None:
        current_id = (
            str(expected_pin.get("plugin_id") or ""),
            str(expected_pin.get("plugin_version") or ""),
            str(expected_pin.get("binding") or ""),
        )
        bound = entry.get("bound_identity")
        if not all(current_id) or bound != current_id:
            return None
    return entry


def dispatch_provider_request(
    url,
    body=None,
    timeout=4.5,
    *,
    allow_inprocess=True,
    expected_pin=None,
    urlopen_fn=urlopen,
):
    handler = resolve_inprocess_handler(url, expected_pin=expected_pin) if (allow_inprocess and body is not None) else None
    if handler is not None:
        call_body = dict(body)
        if url.endswith("/load"):
            call_body.setdefault("_inprocess", True)
        value = invoke_inprocess_bounded(handler, call_body, timeout)
        if not isinstance(value, dict):
            raise ValueError("provider_response_invalid")
        return value
    data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode() if body is not None else None
    req = Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    with urlopen_fn(req, timeout=timeout) as response:
        raw = response.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("provider_response_too_large")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("provider_response_invalid")
    return value
