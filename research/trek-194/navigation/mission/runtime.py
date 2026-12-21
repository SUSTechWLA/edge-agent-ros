"""Install the opt-in Tool and its witness in a private SDD-006 registry."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Thread

from edge_contracts.mission_order import encode
from navigation.verifier_http import Server
from .provider import Provider, Witness, tool, verifier


def _publish(stack, directory, manifest):
    """One private registry owner. Publish complete manifests without clobbering an existing one."""
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / (manifest["id"] + ".json")
    data = encode(manifest)
    with NamedTemporaryFile(dir=directory, suffix=".pending", delete=False) as stream:
        tmp = Path(stream.name)
        stack.callback(tmp.unlink, missing_ok=True)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(tmp, destination)

    def withdraw():
        if destination.is_file() and tmp.samefile(destination) and destination.read_bytes() == data:
            destination.unlink()
    stack.callback(withdraw)


def _listen(stack, endpoint, port):
    server = Server(("127.0.0.1", port), endpoint)
    stack.callback(server.server_close)
    thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
    thread.start()
    stack.callback(thread.join)
    stack.callback(server.shutdown)
    return server.server_port


@contextmanager
def installed(station, registry, database, *, skill=None, ports=(0, 0)):
    """The caller owns admission, retention, and reconciliation before shutdown."""
    with ExitStack() as stack:
        registry = Path(registry)
        provider = Provider(station, database, skill=skill)
        check = Witness(station, skill=skill)
        peer = verifier(_listen(stack, check, ports[1]))
        provider.manifest = tool(_listen(stack, provider, ports[0]))
        _publish(stack, registry/"runtime", peer)
        _publish(stack, registry, provider.manifest)
        try:
            yield provider, peer
        finally:
            provider.draining = True
