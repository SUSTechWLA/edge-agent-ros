"""Isolated, single local route for SDD-189. Never control the Ollama process."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
from threading import Thread


@contextmanager
def local_adapter(root, upstream, model, *, provider="ollama"):
    """Use a new directory. Child owns its environment, server and source journal."""
    from edge_contracts.frontier_brain import route_matches_provider

    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9]\d{0,4})", upstream, re.ASCII)
    if not match or int(match[1]) > 65535:
        raise ValueError("model.local_url_invalid")
    if provider not in ("ollama", "llamacpp") or not route_matches_provider(model, provider) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]{0,127}", model):
        raise ValueError("model.local_model_invalid")
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("model.directory_in_use")
    routes = {"schema_version": 1, "routes": {model: {"provider": provider, "model": model}}}
    with (root / "routes.json").open("x", encoding="utf-8") as stream:
        json.dump(routes, stream)
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"}}
    env["EDGE_MODEL_LOCAL_URL"] = upstream
    with subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(root)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as child:
        ready = Queue()
        reader = Thread(target=lambda: ready.put(child.stdout.readline(16)), daemon=True)
        reader.start()
        try:
            try:
                port = int(ready.get(timeout=10))
            except (Empty, ValueError):
                raise RuntimeError("model.adapter_not_ready") from None
            yield f"http://127.0.0.1:{port}"
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            reader.join()


def _serve(directory):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "model_provider"))
    import provider

    with provider.writer_lock(directory):
        journal = provider.ModuleJournal(directory / "module-events.sqlite")
        try:
            provider.read_routes(directory)
            with provider.Server(("127.0.0.1", 0), provider.Adapter(directory, journal)) as server:
                worker = Thread(target=server.serve_forever, args=(0.025,), daemon=True)
                worker.start()
                print(server.server_port, flush=True)
                try:
                    sys.stdin.buffer.read(1)
                finally:
                    server.shutdown()
                    worker.join()
        finally:
            journal.close()


if __name__ == "__main__":
    _serve(Path(sys.argv[1]))
