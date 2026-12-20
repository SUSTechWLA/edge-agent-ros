"""Trusted SoftRuntime service. Deployment owns role handlers and admission policy."""
import asyncio
from copy import deepcopy
import re
import time

from edge_contracts import model_advice as contract

VERSION = "1.0.0"
PLUGIN = "edge.model.advice"


async def install(host, roles, authorize, *, assembly_digest):
    """Trusted in-process assembly only. Digest covers the deployed role and policy code."""
    if not isinstance(assembly_digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", assembly_digest):
        raise ValueError("model.invalid_assembly_digest")
    descriptor = {
        "id": PLUGIN, "version": VERSION, "kind": "service", "class": "soft", "runtime": "inproc",
        "effects": "read", "hot_reload": True, "content_digest": assembly_digest,
        "provides": [dict(contract.REFERENCE)], "requires": [], "config_schema": {"type": "object"},
        "resources": {"shutdown_ms": 4000, "max_inflight": 1},
    }
    return await host.install(descriptor, provider(roles, authorize))


def provider(roles, authorize):
    """Bind approved async role handlers. Each validates its own facts and response.

    authorize(request) must check the original assignment and its current scope.
    An admitted role consumes a bounded snapshot; no URL, model or Tool comes from
    the service envelope. The consumer must still validate the returned proposal.
    """
    handlers = dict(roles)
    if not callable(authorize) or not handlers or not all(callable(fn) for fn in handlers.values()):
        raise ValueError("model.invalid_policy")

    def apply(ctx):
        async def consult(request):
            identity = contract.check(request)
            frozen = deepcopy(request)
            handler = handlers.get(frozen["role"])
            if handler is None or authorize(deepcopy(frozen)) is not True:
                raise ValueError("model.role_denied")
            remaining = (frozen["expires_ns"] - time.monotonic_ns()) / 1e9
            if remaining <= 0:
                raise ValueError("model.expired")
            # Cancellation only withdraws this result; it cannot establish remote termination.
            proposal = await asyncio.wait_for(handler(deepcopy(frozen)), timeout=remaining)
            if authorize(deepcopy(frozen)) is not True:
                raise ValueError("model.withdrawn")
            reply = dict(schema=contract.SCHEMA, request_sha256=identity, proposal=proposal)
            contract.accept(frozen, reply, revision=frozen["revision"], active=True)
            return reply
        ctx.provide(contract.SERVICE, consult)
    return apply
