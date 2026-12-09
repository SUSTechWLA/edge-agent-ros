"""Standalone replaceable HTTP provider server for `collab_eval` (SDD-096).

Can run out-of-process (`python -B -m collab_eval.server --port 8146`) and be consumed by Console
via `EDGE_COLLAB_EVAL_URL=http://127.0.0.1:8146`.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collab_eval.service import CollabEvalService, MAX_IMPORT_BYTES


class CollabEvalHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _reply(self, status: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
        wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(wire)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(wire)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path == "/health":
            return self._reply(200, {"status": "ready", "plugin": "collab-eval", "version": "1.0.0"})
        params = parse_qs(url.query, keep_blank_values=True)
        code, payload, headers = self.server.service.handle_get(url.path, params)
        self._reply(code, payload, headers)

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        size = int(self.headers.get("Content-Length") or "0")
        if not 0 < size <= MAX_IMPORT_BYTES:
            return self._reply(413, {"error": "collab_eval.payload_too_large"})
        try:
            body = json.loads(self.rfile.read(size).decode("utf-8"))
        except ValueError:
            return self._reply(400, {"error": "collab_eval.invalid_json"})
        code, payload = self.server.service.handle_post(url.path, body)
        self._reply(code, payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/edge-console/collab-eval.sqlite"))
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8146)
    args = parser.parse_args()
    svc = CollabEvalService(args.db)
    try:
        with ThreadingHTTPServer((args.bind, args.port), CollabEvalHTTPHandler) as httpd:
            httpd.service = svc
            httpd.serve_forever()
    finally:
        svc.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
