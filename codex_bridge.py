"""Private Unix-socket bridge with global CLI capacity and no agent workspace mounts."""

import json
import os
from pathlib import Path
import select
import signal
import socketserver
import stat
import threading
import time

from codex_backend import Backend, BackendError, Config, _json, sse_completion
from proxy import ProxyHTTPRequestHandler, UnixHTTPServer


def disconnected(connection):
    poller = select.poll()
    poller.register(connection, select.POLLHUP | select.POLLERR | select.POLLNVAL)
    return bool(poller.poll(0))


class Handler(ProxyHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_):
        pass

    def _answer(self, status, category, *, execution_not_started=False):
        body = json.dumps({"error": {"message": category, "type": "codex_backend_error"}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if execution_not_started:
            self.send_header("X-Aurora-Codex-Execution", "not-started")
        if status == 429:
            self.send_header("Retry-After", "1")
        self.end_headers()
        self.wfile.write(body)

    def _chunk(self, data):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def do_POST(self):
        self.close_connection = True
        started = time.monotonic()
        status = 500
        streaming = False
        model = None
        dispatched = False
        try:
            if self.path != "/api/v1/chat/completions":
                raise BackendError(404, "endpoint not found")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
                raise BackendError(411, "one content length is required")
            try:
                length = int(lengths[0])
            except ValueError:
                raise BackendError(400, "invalid content length") from None
            if not 0 < length <= self.server.backend.config.request_bytes:
                raise BackendError(413, "request size limit")
            remaining = length
            pieces = []
            read_deadline = time.monotonic() + 10
            while remaining:
                if time.monotonic() >= read_deadline:
                    raise BackendError(408, "request body timed out")
                piece = self.rfile.read1(min(remaining, 65536))
                if not piece:
                    raise BackendError(400, "incomplete request body")
                pieces.append(piece)
                remaining -= len(piece)
            try:
                request = _json(b"".join(pieces))
            except (ValueError, UnicodeDecodeError, RecursionError):
                raise BackendError(400, "invalid request JSON") from None
            if (
                isinstance(request, dict)
                and request.get("model") in self.server.backend.config.models
            ):
                model = request["model"]
            last_pulse = time.monotonic()

            def pulse():
                nonlocal last_pulse, streaming
                if request.get("stream") is True and time.monotonic() - last_pulse >= 1:
                    if not streaming:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        streaming = True
                    self._chunk(b": CLI pending\n\n")
                    last_pulse = time.monotonic()

            dispatched = True
            result = self.server.backend.complete(
                request, cancelled=lambda: disconnected(self.connection), pulse=pulse
            )
            status = 200
            if request.get("stream") is True:
                if not streaming:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    streaming = True
                for chunk in sse_completion(
                    result, request.get("stream_options", {}).get("include_usage", False)
                ):
                    self._chunk(chunk)
                self.wfile.write(b"0\r\n\r\n")
            else:
                body = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
        except BackendError as error:
            status = error.status
            if streaming:
                self._chunk(
                    b"data: "
                    + json.dumps({"error": {"message": error.category}}).encode()
                    + b"\n\n"
                )
            elif status != 499:
                self._answer(
                    status,
                    error.category,
                    execution_not_started=not dispatched or error.execution_not_started,
                )
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            status = 499
            if dispatched:
                self.server.backend._operator_hold.set()
        except Exception:
            status = 500
            if dispatched:
                self.server.backend._operator_hold.set()
            if not streaming:
                self._answer(500, "bridge failure", execution_not_started=not dispatched)
        finally:
            print(
                json.dumps(
                    {
                        "event": "codex_request",
                        "model": model,
                        "status": status,
                        "duration_seconds": round(time.monotonic() - started, 3),
                    }
                ),
                flush=True,
            )


class Server(UnixHTTPServer):
    daemon_threads = False
    block_on_close = True
    request_queue_size = 64

    def __init__(self, path, backend):
        self.backend = backend
        self._connections = threading.BoundedSemaphore(
            backend.config.concurrency + backend.config.waiting + 4
        )
        super().__init__(str(path), Handler)

    def server_bind(self):
        # Never unlink an existing active listener or other filesystem object.
        socketserver.TCPServer.server_bind(self)
        os.chmod(self.server_address, 0o660)
        self.server_name = "unix"
        self.server_port = 0

    def process_request(self, request, client_address):
        if not self._connections.acquire(blocking=False):
            try:
                request.settimeout(0.1)
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\nRetry-After: 1\r\nX-Aurora-Codex-Execution: not-started\r\n\r\n"
                )
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connections.release()


def main():
    # The live gate is checked before constructing any CLI subprocess or auth directory.
    try:
        config = Config.from_env()
        config.verify_runtime()
        backend = Backend(config)
    except (BackendError, ValueError):
        raise SystemExit("Codex bridge is disabled or has invalid operator configuration") from None
    path = Path(os.environ.get("CODEX_BRIDGE_SOCKET", "/codex-bridge/core.sock"))
    parent = path.parent
    if not parent.is_dir() or parent.is_symlink():
        raise SystemExit("bridge socket parent must be an operator-provisioned directory")
    server = Server(path, backend)
    server.timeout = 0.2
    bound = path.stat()
    stopping = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopping.set())
    try:
        while not stopping.is_set():
            server.handle_request()
    finally:
        backend.close()
        server.server_close()
        try:
            current = path.lstat()
            if stat.S_ISSOCK(current.st_mode) and current.st_ino == bound.st_ino:
                path.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    main()
