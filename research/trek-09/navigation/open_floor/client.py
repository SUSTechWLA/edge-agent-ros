"""Local read-only SDD-039 dependency. The directory, never a task, supplies the URL."""
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit

from edge_contracts.trace_content import encoded
from navigation.verifier_http import MAX_BODY, payload


def frontier_client(endpoint):
    url = urlsplit(endpoint)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port
            or url.path != "/frontier" or url.username is not None or url.query or url.fragment):
        raise ValueError("invalid_frontier_endpoint")

    def request(frame):
        conn = HTTPConnection(url.hostname, url.port, timeout=2.)
        try:
            conn.request("POST", url.path, encoded(frame), {"Content-Type": "application/json"})
            response = conn.getresponse()
            raw = response.read(MAX_BODY + 1)
            if response.status != 200 or len(raw) > MAX_BODY:
                raise ValueError("frontier_response_unavailable")
            return payload(raw)
        except (OSError, HTTPException) as exc:
            raise ValueError("frontier_transport_unavailable") from exc
        finally:
            conn.close()

    return request
