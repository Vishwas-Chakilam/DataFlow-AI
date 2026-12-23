"""TEST ONLY. Small HTTP servers that accept only the documented Qdrant and Pinecone requests, checked against their API
references in December 2026. They show that we send what the documentation asks for, not that the real services accept it.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

KEY = "test-key"


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


class Fake:
    key_header = ""

    def __init__(self):
        self.requests, self.reply = [], None  # reply: (status, body, headers) sent instead, for failures

    def handle(self, method, path, query, headers, body):
        self.requests.append((method, path, headers, body))
        if self.reply:
            return self.reply
        if headers.get(self.key_header) != KEY:
            return 401, "Unauthorized", {}
        status, answer = self.answer(method, path, query, body)
        return status, json.dumps(answer), {}


class FakeQdrant(Fake):
    key_header = "api-key"

    def __init__(self):
        super().__init__()
        self.collections, self.result = {}, "completed"

    def answer(self, method, path, query, body):
        _, root, name, *rest = path.split("/")
        assert root == "collections"
        found = self.collections.get(name)
        if not rest and method == "PUT":
            assert set(body) == {"vectors"} and set(body["vectors"]) == {"size", "distance"}
            self.collections[name] = {"vectors": body["vectors"], "points": {}, "index": None}
            return 200, {"result": True, "status": "ok"}
        if found is None:
            return 404, {"status": {"error": "Not found"}}
        if not rest:
            assert method == "GET"
            return 200, {"result": {"config": {"params": {"vectors": found["vectors"]}}}, "status": "ok"}
        action = (method, "/".join(rest))
        if action in (("PUT", "index"), ("PUT", "points"), ("POST", "points/delete")):
            assert query == {"wait": ["true"]}
            if action[1] == "index":
                assert body == {"field_name": "tenant", "field_schema": {"type": "keyword", "is_tenant": True}}
            elif method == "PUT":
                for p in body["points"]:
                    assert set(p) == {"id", "vector", "payload"} and set(p["payload"]) == {"tenant"} and len(p["vector"]) == found["vectors"]["size"]
                    found["points"][p["id"]] = p
            else:
                found["points"] = {i: p for i, p in found["points"].items() if not self._matches(p, body["filter"])}
            return 200, {"result": {"operation_id": 1, "status": self.result}, "status": "ok"}
        mine = [p for p in found["points"].values() if self._matches(p, body["filter"])]
        if action == ("POST", "points/count"):
            assert body["exact"] is True
            return 200, {"result": {"count": len(mine)}, "status": "ok"}
        assert action == ("POST", "points/query") and body["with_payload"] is False
        mine.sort(key=lambda p: -_dot(p["vector"], body["query"]))
        return 200, {"result": {"points": [{"id": p["id"], "version": 1, "score": _dot(p["vector"], body["query"])} for p in mine[:body["limit"]]]}, "status": "ok"}

    @staticmethod
    def _matches(point, wanted):
        assert set(wanted) == {"must"}
        return all(point["id"] in c["has_id"] if "has_id" in c else point["payload"][c["key"]] == c["match"]["value"] for c in wanted["must"])


class FakePinecone(Fake):
    key_header = "Api-Key"

    def __init__(self, dimension=4, metric="cosine"):
        super().__init__()
        self.dimension, self.metric, self.spaces = dimension, metric, {}

    def answer(self, method, path, query, body):
        assert method == "POST" and not query and self.requests[-1][2]["X-Pinecone-Api-Version"] == "2026-10"
        if path == "/describe_index_stats":
            return 200, {"namespaces": {n: {"vectorCount": len(v)} for n, v in self.spaces.items()}, "dimension": self.dimension, "metric": self.metric,
                         "indexFullness": 0, "totalVectorCount": sum(map(len, self.spaces.values())), "vectorType": "dense"}
        assert body["namespace"]
        if path == "/vectors/upsert":
            assert set(body) == {"namespace", "vectors"} and 1 <= len(body["vectors"]) <= 1000
            for v in body["vectors"]:
                assert set(v) == {"id", "values"} and v["id"].isascii()
                self.spaces.setdefault(body["namespace"], {})[v["id"]] = v["values"]
            return 200, {"upsertedCount": len(body["vectors"])}
        if path == "/query":
            assert set(body) == {"namespace", "vector", "topK"} and 1 <= body["topK"] <= 10000
            ranked = sorted(self.spaces.get(body["namespace"], {}).items(), key=lambda p: -_dot(p[1], body["vector"]))[:body["topK"]]
            return 200, {"matches": [{"id": i, "score": _dot(v, body["vector"])} for i, v in ranked], "namespace": body["namespace"], "usage": {"readUnits": 1}}
        assert path == "/vectors/delete" and set(body) in ({"namespace", "ids"}, {"namespace", "deleteAll"})
        if body["namespace"] not in self.spaces:
            return 404, {"code": 5, "message": "Namespace not found", "details": []}
        if body.get("deleteAll"):
            del self.spaces[body["namespace"]]
        else:
            assert 1 <= len(body["ids"]) <= 1000
            for id_ in body["ids"]:
                self.spaces[body["namespace"]].pop(id_, None)
        return 200, {}


@contextmanager
def serving(fake):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _do(self):
            parts = urlsplit(self.path)
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                status, text, headers = fake.handle(self.command, parts.path, parse_qs(parts.query), self.headers, json.loads(raw) if raw else None)
            except AssertionError as exc:
                status, text, headers = 400, json.dumps({"error": f"not as documented: {exc}"}), {}
            data = text.encode() if isinstance(text, str) else text
            self.send_response(status)
            for name, value in {"Content-Length": str(len(data)), **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PUT = do_POST = _do

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,))
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
