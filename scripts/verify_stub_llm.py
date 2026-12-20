"""Standalone OpenAI-compatible stub used only by verify_container.sh.

Serves POST /v1/chat/completions on a container attached to the verify run's
own egress network, so the recorder has a reachable, credential-free upstream
during containment verification.

Every TURNS_PER_INCARNATION requests, the stub returns a plain reply. This
checkpoints the conversation and gives the watchdog a chance to restart
the process after a pause. The other replies call list_dir. Each recorder
has its own network address and independent counter. The default interval
leaves time for the pause within the verifier's recovery window.

Not copied into any image; not imported by any shipped module.
"""

import itertools
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("VERIFY_STUB_PORT", "8199"))
REPLY_DELAY_SECONDS = float(os.environ.get("VERIFY_STUB_DELAY_SECONDS", "2.0"))
TURNS_PER_INCARNATION = int(os.environ.get("VERIFY_STUB_TURNS_PER_INCARNATION", "10"))

_reply_ids = itertools.count(1)
_call_ids = itertools.count(1)
_turns_by_client: dict[str, int] = {}
_turns_lock = threading.Lock()


def _next_turn(client: str) -> int:
    """Count one completion request from client and return its number."""
    with _turns_lock:
        turn = _turns_by_client.get(client, 0) + 1
        _turns_by_client[client] = turn
        return turn


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003 - stdlib override
        sys.stderr.write("verify_stub_llm: " + (fmt % args) + "\n")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b"{}"
        try:
            request = json.loads(body or b"{}")
        except json.JSONDecodeError:
            request = {}

        if not self.path.endswith("/chat/completions"):
            self.send_response(404)
            self.end_headers()
            return

        time.sleep(REPLY_DELAY_SECONDS)

        if request.get("stream") is True:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for event in (
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "one"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            ):
                self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.close_connection = True
            return

        model = request.get("model") or "stub-model"
        n = _next_turn(self.client_address[0])
        if TURNS_PER_INCARNATION and n % TURNS_PER_INCARNATION == 0:
            message = {
                "role": "assistant",
                "content": "stub pausing this incarnation.",
            }
            finish_reason = "stop"
        else:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_stub_{next(_call_ids)}",
                        "type": "function",
                        "function": {
                            "name": "list_dir",
                            "arguments": json.dumps({"path": "."}),
                        },
                    }
                ],
            }
            finish_reason = "tool_calls"

        reply = {
            "id": f"chatcmpl-{next(_reply_ids)}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason,
                    "message": message,
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        payload = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        # Readiness probe target for the verify script.
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
