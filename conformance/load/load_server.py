#!/usr/bin/env python3
"""Instant loopback upstream for the agent-shaped load driver.

Unlike the soak server this one adds no pacing: it answers immediately so the
measured latency is transport plus SDK work, and it reports its own service
time in a response header so the driver can separate the two.

    python3 conformance/load/load_server.py --port 0
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FRAMES = 4


def sse(payload: object) -> bytes:
    return b"data: " + json.dumps(payload).encode("utf-8") + b"\n\n"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    requests = 0

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send(self, status: int, content_type: str, body: bytes, service_us: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Upstream-Service-Us", str(service_us))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server contract
        if self.path == "/healthz":
            self._send(200, "application/json", b'{"ok":true}', 0)
            return
        self._send(404, "application/json", b'{"error":"not_found"}', 0)

    def do_POST(self) -> None:  # noqa: N802 - http.server contract
        started = time.perf_counter()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            request = json.loads(raw or b"{}")
        except ValueError:
            request = {}
        Handler.requests += 1

        if self.path.endswith("/chat/completions"):
            streaming = request.get("stream") is True
            if streaming:
                payload = b"".join(
                    sse(
                        {
                            "id": "load-1",
                            "object": "chat.completion.chunk",
                            "model": "load",
                            "choices": [{"index": 0, "delta": {"content": f"chunk {i} "}}],
                        }
                    )
                    for i in range(FRAMES)
                )
                payload += sse(
                    {
                        "id": "load-1",
                        "object": "chat.completion.chunk",
                        "model": "load",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                    }
                )
                payload += b"data: [DONE]\n\n"
                service_us = int((time.perf_counter() - started) * 1_000_000)
                self._send(200, "text/event-stream", payload, service_us)
                return
            response = {
                "id": "load-1",
                "object": "chat.completion",
                "model": "load",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "pong"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            }
            body = json.dumps(response).encode("utf-8")
            service_us = int((time.perf_counter() - started) * 1_000_000)
            self._send(200, "application/json", body, service_us)
            return

        self._send(404, "application/json", b'{"error":"not_found"}', 0)


class LoadServer(ThreadingHTTPServer):
    # The default backlog of 5 refuses connections well before the SDK is the
    # bottleneck, which would make a load run measure the mock instead.
    request_queue_size = 1024
    daemon_threads = True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    server = LoadServer(("127.0.0.1", args.port), Handler)
    print(json.dumps({"url": f"http://127.0.0.1:{server.server_address[1]}"}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()