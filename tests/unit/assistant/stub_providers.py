"""Small servers that speak each provider's wire format, so the real client libraries can be used in tests. Nothing leaves this computer."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

CODE = "4821"


class Stub:
    """Asks for the tool once, then answers with what the tool returned. Records every request."""

    def __init__(self, kind: str, status: int = 200):
        self.kind, self.status, self.seen = kind, status, []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_: Any) -> None:
                pass

            def _reply(self, status: int, body: str, content_type: str = "application/json", **headers: str) -> None:
                data = body.encode()
                self.send_response(status)
                self.send_header("content-type", content_type)
                self.send_header("content-length", str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                stub.seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": None})
                self._reply(*stub.listing())

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                stub.seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                if stub.status == 302:
                    self._reply(302, "", location="http://169.254.169.254/latest")
                elif stub.status != 200:
                    self._reply(stub.status, json.dumps({"error": {"message": f"refused for key {self.headers.get('authorization', '')}", "type": "invalid_request_error", "code": stub.status, "status": "X"}}))
                else:
                    self._reply(200, getattr(stub, stub.kind)(body), "text/event-stream")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def listing(self) -> tuple[int, str]:
        if self.kind == "gemini":
            return 200, json.dumps({"models": [{"name": "models/chat-b", "supportedGenerationMethods": ["generateContent"]}, {"name": "models/chat-a", "supportedGenerationMethods": ["generateContent"]},
                                               {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]}]})
        if self.kind == "anthropic":
            return 200, json.dumps({"data": [{"type": "model", "id": i, "display_name": i, "created_at": "2026-01-01T00:00:00Z"} for i in ("chat-b", "chat-a")], "has_more": False, "first_id": "chat-b", "last_id": "chat-a"})
        return 200, json.dumps({"object": "list", "data": [{"id": i, "object": "model", "created": 1, "owned_by": "x"} for i in ("chat-b", "chat-a")]})

    def openai(self, body: dict[str, Any]) -> str:
        def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
            return {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": body["model"], "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

        if body["messages"][-1]["role"] == "tool":
            events = [chunk({"role": "assistant", "content": "The code "}), chunk({"content": f"is {CODE}."}), chunk({}, "stop")]
        else:
            call = {"index": 0, "id": "call_1", "type": "function", "function": {"name": "look_up_code", "arguments": ""}}
            events = [chunk({"role": "assistant", "tool_calls": [call]}), chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"word":'}}]}),
                      chunk({"tool_calls": [{"index": 0, "function": {"arguments": ' "river"}'}}]}), chunk({}, "tool_calls")]
        events.append({"id": "c", "object": "chat.completion.chunk", "created": 1, "model": body["model"], "choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}})
        return "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"

    def anthropic(self, body: dict[str, Any]) -> str:
        last = body["messages"][-1]["content"]
        answered = isinstance(last, list) and any(b.get("type") == "tool_result" for b in last)
        events: list[dict[str, Any]] = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": body["model"], "content": [], "stop_reason": None, "stop_sequence": None,
                                                                             "usage": {"input_tokens": 11, "output_tokens": 1}}}]
        if answered:
            events += [{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}, {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "The code "}},
                       {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": f"is {CODE}."}}]
        else:
            events += [{"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "look_up_code", "input": {}}},
                       {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"word": '}}, {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '"river"}'}}]
        events += [{"type": "content_block_stop", "index": 0}, {"type": "message_delta", "delta": {"stop_reason": "end_turn" if answered else "tool_use", "stop_sequence": None}, "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
        return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)

    def gemini(self, body: dict[str, Any]) -> str:
        answered = any("functionResponse" in p for p in body["contents"][-1]["parts"])
        parts = [[{"text": "The code "}], [{"text": f"is {CODE}."}]] if answered else [[{"functionCall": {"name": "look_up_code", "args": {"word": "river"}}}]]
        usage = {"promptTokenCount": 11, "candidatesTokenCount": 5, "totalTokenCount": 16}
        found = [{"candidates": [{"content": {"role": "model", "parts": p}, "index": 0, **({"finishReason": "STOP"} if i == len(parts) - 1 else {})}], "usageMetadata": usage} for i, p in enumerate(parts)]
        return "".join(f"data: {json.dumps(f)}\r\n\r\n" for f in found)
