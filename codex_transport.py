"""Recorder-to-bridge transport; carries no auth and propagates caller disconnects."""

import contextlib
import http.client
import select
import socket
import threading
import urllib.error


@contextlib.contextmanager
def forward(request, path, client, timeout=650):
    connection = http.client.HTTPConnection("unix", timeout=timeout)
    upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    upstream.settimeout(timeout)
    stopped = threading.Event()

    def watch():
        while not stopped.wait(0.1):
            try:
                poller = select.poll()
                poller.register(client, select.POLLHUP | select.POLLERR | select.POLLNVAL)
                if poller.poll(0):
                    upstream.shutdown(socket.SHUT_RDWR)
                    return
            except OSError:
                return

    watcher = threading.Thread(target=watch, daemon=True)
    try:
        upstream.connect(path)
        connection.sock = upstream
        watcher.start()
        connection.request(
            "POST",
            "/api/v1/chat/completions",
            body=request.data,
            headers={"Content-Type": "application/json", "Connection": "close"},
        )
        response = connection.getresponse()
        if response.status >= 400:
            raise urllib.error.HTTPError(
                "codex-unix", response.status, "Codex bridge error", response.headers, response
            )
        try:
            yield response
        finally:
            response.close()
    finally:
        stopped.set()
        connection.close()
        upstream.close()
        if watcher.ident is not None:
            watcher.join(timeout=0.5)
