"""Offline replay server for the Phase 9 conformance corpora.

Serves recorded turns over HTTP so any SDK's Native Provider can be driven
against real provider payloads without network access, credentials or quota.

One canonical frame list per turn is rendered into the four wire framings the
SDKs must parse (SSE, NDJSON, Amazon Event Stream, non-streaming JSON), so a
single corpus exercises every transport path.

Fault injection is deterministic and seeded, because "random chunking" that
changes between runs cannot be bisected:
  --chunk N            fixed chunk size in bytes
  --chunk random --seed S   seeded random chunk sizes in [1, N]
  --delay-ms M         pause between chunks (exercises idle timeouts)
  --disconnect-after K stop writing after K chunks and close the socket
  --truncate-mid-byte  cut a multi-byte UTF-8 sequence in half

Usage (prints "base=<url>" on stdout, one line, then serves):
    python3 conformance/replay/server/replay_server.py --corpus <dir> --port 0
"""

from __future__ import annotations

import argparse
import json
import random
import struct
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROTOCOL_ROUTES = {
    "openai_chat_completions": "/v1/chat/completions",
    "openai_responses": "/v1/responses",
    "anthropic_messages": "/v1/messages",
    "azure_openai": "/openai/deployments/replay/chat/completions?api-version=2024-10-21",
    "ollama": "/api/chat",
    "cohere": "/v2/chat",
    "aws_bedrock": "/model/replay/converse",
    "google_gemini": "/v1beta/models/replay:generateContent",
    "google_vertex_ai": "/v1/projects/replay/locations/global/publishers/google/models/replay:generateContent",
}

STREAM_ROUTES = {
    "openai_chat_completions": "/v1/chat/completions",
    "openai_responses": "/v1/responses",
    "anthropic_messages": "/v1/messages",
    "azure_openai": "/openai/deployments/replay/chat/completions?api-version=2024-10-21",
    "ollama": "/api/chat",
    "cohere": "/v2/chat",
    "aws_bedrock": "/model/replay/converse-stream",
    "google_gemini": "/v1beta/models/replay:streamGenerateContent?alt=sse",
    "google_vertex_ai": "/v1/projects/replay/locations/global/publishers/google/models/replay:streamGenerateContent?alt=sse",
}

CONTENT_TYPES = {
    "none": "application/json",
    "sse": "text/event-stream",
    "ndjson": "application/x-ndjson",
    "amazon_eventstream": "application/vnd.amazon.eventstream",
}


def render_sse(frame: dict[str, Any]) -> bytes:
    out = []
    if frame.get("event"):
        out.append(b"event: " + frame["event"].encode("utf-8") + b"\n")
    if frame.get("id"):
        out.append(b"id: " + frame["id"].encode("utf-8") + b"\n")
    data = frame.get("data", "")
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for line in data.split("\n"):
        out.append(b"data: " + line.encode("utf-8") + b"\n")
    out.append(b"\n")
    return b"".join(out)


def render_ndjson(frame: dict[str, Any]) -> bytes:
    data = frame.get("data", "")
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return data.encode("utf-8") + b"\n"


def _eventstream_header(name: str, value: str) -> bytes:
    name_bytes = name.encode("utf-8")
    value_bytes = value.encode("utf-8")
    return (
        bytes([len(name_bytes)])
        + name_bytes
        + bytes([7])  # string type
        + struct.pack(">H", len(value_bytes))
        + value_bytes
    )


def render_eventstream(frame: dict[str, Any]) -> bytes:
    event = (frame.get("event") or "message").encode("utf-8")
    data = frame.get("data", "")
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = data.encode("utf-8")
    headers = _eventstream_header(":event-type", event.decode("utf-8"))
    headers += _eventstream_header(":content-type", "application/json")
    headers += _eventstream_header(":message-type", "event")
    total = 12 + len(headers) + len(payload) + 4
    prelude = struct.pack(">II", total, len(headers))[:-1]
    prelude_crc = zlib.crc32(prelude) & 0xFFFFFFFF
    body = prelude + struct.pack(">I", prelude_crc) + headers + payload
    message_crc = zlib.crc32(body) & 0xFFFFFFFF
    return body + struct.pack(">I", message_crc)


RENDERERS = {
    "sse": render_sse,
    "ndjson": render_ndjson,
    "amazon_eventstream": render_eventstream,
}


class Corpus:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.meta = json.loads((directory / "corpus.json").read_text(encoding="utf-8"))
        self.protocol = self.meta["protocol"]
        self.framing = self.meta["framing"]
        self.turns = self.meta["files"]["turns"]
        self.expectations = json.loads((directory / self.meta["files"]["expectations"]).read_text(encoding="utf-8")) \
            if (directory / self.meta["files"]["expectations"]).exists() else {}

    def turn(self, index: int) -> dict:
        entry = self.turns[index]
        base = self.directory / entry["request"]
        request = json.loads(base.read_text(encoding="utf-8"))
        response = json.loads((self.directory / entry["response"]).read_text(encoding="utf-8"))
        frames = None
        frames_name = entry.get("streamFrames")
        if frames_name:
            frames = json.loads((self.directory / frames_name).read_text(encoding="utf-8"))
        return {"request": request, "response": response, "frames": frames}

    def expected(self, index: int) -> dict:
        for item in self.expectations.get("turns", []):
            if item["index"] == index:
                return item
        raise KeyError(index)


def subset_mismatch(expected: Any, actual: Any, path: str = "$") -> list[str]:
    """Return the paths where actual disagrees with expected (subset match).

    Arrays must match element by element; objects may carry extra keys, because
    a provider accepts fields the recording never exercised.
    """
    problems: list[str] = []
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [f"{path}: expected object, got {type(actual).__name__}"]
        for key, value in expected.items():
            if key not in actual:
                problems.append(f"{path}.{key}: missing")
            else:
                problems.extend(subset_mismatch(value, actual[key], f"{path}.{key}"))
        return problems
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return [f"{path}: expected array, got {type(actual).__name__}"]
        if len(expected) > len(actual):
            return [f"{path}: expected at least {len(expected)} items, got {len(actual)}"]
        for index, value in enumerate(expected):
            problems.extend(subset_mismatch(value, actual[index], f"{path}[{index}]"))
        return problems
    if expected != actual:
        return [f"{path}: expected {expected!r}, got {actual!r}"]
    return problems


class State:
    def __init__(self, corpus: Corpus) -> None:
        self.corpus = corpus
        self.lock = threading.Lock()
        self.served = 0
        self.mismatches: list[dict] = []

    def next_turn(self, body: dict) -> tuple[int, dict]:
        with self.lock:
            index = min(self.served, len(self.corpus.turns) - 1)
            turn = self.corpus.turn(index)
            problems = subset_mismatch(turn["request"], body)
            self.mismatches.append({"turn": index, "problems": problems})
            self.served += 1
            return index, turn


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: State
    options: argparse.Namespace

    def log_message(self, fmt: str, *args: Any) -> None:  # keep stderr quiet by default
        if self.options.verbose:
            super().log_message(fmt, *args)

    def _json(self, status: int, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - http.server contract
        path = self.path.split("?")[0]
        if path == "/healthz":
            self._json(200, {"ok": True})
            return
        if path == "/__replay__/state":
            with self.state.lock:
                self._json(
                    200,
                    {
                        "corpus": self.state.corpus.meta["id"],
                        "protocol": self.state.corpus.protocol,
                        "served": self.state.served,
                        "mismatches": self.state.mismatches,
                    },
                )
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server contract
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            self._json(400, {"error": "invalid_json"})
            return
        index, turn = self.state.next_turn(body)
        streaming = self._wants_stream(body)
        if streaming and turn["frames"]:
            self._stream(turn["frames"])
        else:
            self._json(200, turn["response"])

    def _wants_stream(self, body: dict) -> bool:
        if self.options.force_stream:
            return True
        if isinstance(body, dict) and body.get("stream") is True:
            return True
        return "alt=sse" in self.path

    def _chunks(self, blob: bytes) -> list[bytes]:
        if self.options.chunk is None:
            return [blob]
        if self.options.chunk == "random":
            rng = random.Random(self.options.seed)
            out, offset = [], 0
            while offset < len(blob):
                size = rng.randint(1, self.options.chunk_max)
                out.append(blob[offset : offset + size])
                offset += size
            return out
        size = int(self.options.chunk)
        return [blob[offset : offset + size] for offset in range(0, len(blob), size)]

    def _stream(self, frames: list[dict[str, Any]]) -> None:
        framing = self.state.corpus.framing if self.state.corpus.framing != "none" else "sse"
        if self.options.framing:
            framing = self.options.framing
        render = RENDERERS[framing]
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES[framing])
        self.send_header("Cache-Control", "no-store")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        blob = b"".join(render(frame) for frame in frames)
        if self.options.truncate_mid_byte:
            blob = _cut_multibyte(blob)
        chunks = self._chunks(blob)
        limit = len(chunks)
        if self.options.disconnect_after is not None:
            limit = min(limit, self.options.disconnect_after)
        try:
            for position in range(limit):
                piece = chunks[position]
                self.wfile.write(b"%x\r\n" % len(piece) + piece + b"\r\n")
                self.wfile.flush()
                if self.options.delay_ms:
                    time.sleep(self.options.delay_ms / 1000.0)
            if limit == len(chunks) and self.options.disconnect_after is None:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            else:
                # Abrupt close: no terminating chunk, so the client sees a
                # truncated body exactly like a dropped upstream connection.
                self.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


def _cut_multibyte(blob: bytes) -> bytes:
    """Truncate the blob in the middle of the first multi-byte UTF-8 sequence."""
    offset = 0
    while offset < len(blob):
        byte = blob[offset]
        width = 1 if byte < 0x80 else 2 if byte >> 5 == 0b110 else 3 if byte >> 4 == 0b1110 else 4 if byte >> 3 == 0b11110 else 1
        if width > 1 and offset + width <= len(blob):
            return blob[: offset + 1]
        offset += width
    return blob


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--chunk", default=None)
    parser.add_argument("--chunk-max", type=int, default=7)
    parser.add_argument("--seed", type=int, default=20260101)
    parser.add_argument("--delay-ms", type=int, default=0)
    parser.add_argument("--disconnect-after", type=int, default=None)
    parser.add_argument("--truncate-mid-byte", action="store_true")
    parser.add_argument("--framing", choices=sorted(RENDERERS), default=None)
    parser.add_argument("--force-stream", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    corpus = Corpus(args.corpus)
    Handler.state = State(corpus)
    Handler.options = args
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"base=http://127.0.0.1:{server.server_address[1]}", flush=True)
    print(f"protocol={corpus.protocol}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()