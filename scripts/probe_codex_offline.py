"""Exercise the exact worker argv and collector against a loopback fake provider.

No saved authentication, credentials, external model endpoints or model inference
are used. The fake server records tool names and schema presence only.
"""

import argparse
import hashlib
import http.server
import json
from pathlib import Path
import sys
import tempfile
import threading


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from codex_backend import Backend, BackendError, Config, MODELS, PINNED_VERSION  # noqa: E402


def tool_names(tool):
    name = tool.get("name") or tool.get("function", {}).get("name") or tool.get("type")
    return [name] + [name for child in tool.get("tools", []) for name in tool_names(child)]


class FakeProvider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_error(503)

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 2_000_000:
            self.send_error(413)
            return
        request = json.loads(self.rfile.read(length))
        schema = request.get("text", {}).get("format", {}).get("schema")
        self.server.manifests.append(
            {
                "path": self.path,
                "model": request.get("model"),
                "tools": [name for tool in request.get("tools", []) for name in tool_names(tool)],
                "structured_schema_present": isinstance(schema, dict),
                "structured_schema_required": schema.get("required") if schema else None,
            }
        )
        events = [
            {"type": "response.created", "response": {"id": "resp_offline"}},
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "message",
                    "id": "msg_offline",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps(self.server.final)}],
                },
            },
            {
                "type": "response.completed",
                "response": {
                    "id": "resp_offline",
                    "usage": {
                        "input_tokens": 10,
                        "input_tokens_details": {"cached_tokens": 3},
                        "output_tokens": 4,
                        "output_tokens_details": {"reasoning_tokens": 0},
                        "total_tokens": 14,
                    },
                },
            },
        ]
        output = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(output)))
        self.end_headers()
        self.wfile.write(output)


class OfflineBackend(Backend):
    """Keep every production argument, overriding only the model provider."""

    def __init__(self, config, port):
        super().__init__(config)
        self.port = port

    def _argv(self, directory, model, effort):
        argv = super()._argv(directory, model, effort)
        overrides = {
            "model_providers.offline_probe.name": "Offline loopback probe",
            "model_providers.offline_probe.base_url": f"http://127.0.0.1:{self.port}/v1",
            "model_providers.offline_probe.wire_api": "responses",
            "model_providers.offline_probe.requires_openai_auth": False,
            "model_providers.offline_probe.request_max_retries": 0,
            "model_providers.offline_probe.stream_max_retries": 0,
            "model_providers.offline_probe.stream_idle_timeout_ms": 1000,
            "model_provider": "offline_probe",
        }
        appended = []
        for name, value in overrides.items():
            appended.extend(["-c", name + "=" + json.dumps(value)])
        return argv[:-1] + appended + argv[-1:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    options = parser.parse_args()
    if not options.codex.is_absolute() or not options.evidence.is_absolute():
        parser.error("paths must be absolute")
    options.evidence.parent.mkdir(parents=True, exist_ok=True)
    server = http.server.HTTPServer(("127.0.0.1", 0), FakeProvider)
    server.manifests = []
    server.final = {"content": "offline completion", "tool_calls": []}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results = []
    try:
        with tempfile.TemporaryDirectory(prefix="aurora-prime-offline-auth-") as auth:
            config = Config(
                str(options.codex),
                auth,
                str(ROOT / "codex_models.json"),
                timeout=15,
                queue_seconds=1,
            )
            config.verify_runtime()
            backend = OfflineBackend(config, server.server_port)
            try:
                for model in MODELS:
                    for case in ("text", "function"):
                        request = {
                            "model": model,
                            "messages": [{"role": "user", "content": "offline synthetic request"}],
                        }
                        if case == "function":
                            request.update(
                                tools=[
                                    {
                                        "type": "function",
                                        "function": {
                                            "name": "read_file",
                                            "parameters": {
                                                "type": "object",
                                                "properties": {"path": {"type": "string"}},
                                                "required": ["path"],
                                            },
                                        },
                                    }
                                ],
                                tool_choice="required",
                            )
                            server.final = {
                                "content": None,
                                "tool_calls": [{"name": "read_file", "arguments": '{"path":"x"}'}],
                            }
                        else:
                            server.final = {"content": "offline completion", "tool_calls": []}
                        try:
                            completion = backend.complete(request)
                            usage = completion.get("usage")
                            passed = usage == {
                                "prompt_tokens": 10,
                                "completion_tokens": 4,
                                "total_tokens": 14,
                                "prompt_tokens_details": {"cached_tokens": 3},
                            }
                            results.append(
                                {
                                    "model": model,
                                    "case": case,
                                    "accepted": True,
                                    "usage": usage,
                                    "usage_matches": passed,
                                    "finish_reason": completion["choices"][0]["finish_reason"],
                                }
                            )
                        except BackendError as error:
                            results.append(
                                {
                                    "model": model,
                                    "case": case,
                                    "accepted": False,
                                    "status": error.status,
                                    "category": error.category,
                                }
                            )
                cleanup = not backend._processes
            finally:
                backend.close()
    finally:
        server.shutdown()
        server.server_close()
    evidence = {
        "cli_version": PINNED_VERSION,
        "provider": "loopback fake Responses server; no credentials or external inference",
        "production_argv": "Backend._argv unchanged except appended custom loopback provider",
        "production_process_wrapper_and_collector": True,
        "production_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in (
                "codex_backend.py",
                "codex_worker.py",
                "codex_models.json",
                "codex_instructions.txt",
            )
        },
        "manifests": server.manifests,
        "results": results,
        "process_custody_empty": cleanup,
        "passed": cleanup
        and len(server.manifests) == 6
        and all(not m["tools"] and m["structured_schema_present"] for m in server.manifests)
        and all(r["accepted"] and r["usage_matches"] for r in results),
    }
    options.evidence.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence, indent=2))
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
