"""Shared loopback transport for the SDD-006 navigation verification providers."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json

from edge_contracts.skill_catalog import distinct_object
from edge_contracts.trace_content import encoded

MAX_BODY = 128 * 1024


def payload(raw):
    def invalid(_):
        raise ValueError("invalid constant")
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=distinct_object, parse_constant=invalid)
    if not isinstance(result, dict):
        raise ValueError("expected object")
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if self.path != self.server.verifier.path or not 0 < size <= MAX_BODY:
                self.send_error(400)
                return
            data = encoded(self.server.verifier.reply(payload(self.rfile.read(size))))
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Server(HTTPServer):
    def __init__(self, address, verifier):
        self.verifier = verifier
        super().__init__(address, Handler)

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(2.)
        return sock, addr
