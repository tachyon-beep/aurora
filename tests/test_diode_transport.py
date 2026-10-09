"""Exercise the real urllib handlers with deterministic DNS and socket peers."""

import io
import socket
import ssl

import pytest

import diode


PUBLIC = "93.184.216.34"
PUBLIC_V6 = "2606:4700:4700::1111"


def addrinfo(address, port):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    target = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
    return family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", target


@pytest.fixture
def network(monkeypatch):
    class Network:
        answers = [PUBLIC]
        resolutions = []
        connections = []
        sent = []
        sockets = []
        responses = []
        peer = None
        fail = set()

    state = Network()

    def resolve(host, port, *args, **kwargs):
        state.resolutions.append((host, port))
        answers = state.answers(host, port) if callable(state.answers) else state.answers
        return [addrinfo(address, port or 0) for address in answers]

    class Socket:
        def __init__(self, *args):
            self.closed = False
            state.sockets.append(self)

        def settimeout(self, timeout):
            self.timeout = timeout

        def setsockopt(self, *args):
            pass

        def connect(self, target):
            self.target = target
            state.connections.append(target)
            if target[0] in state.fail:
                raise OSError("unreachable")

        def getpeername(self):
            return state.peer or self.target

        def sendall(self, data):
            state.sent.append(data)

        def makefile(self, *args):
            response = (
                state.responses.pop(0)
                if state.responses
                else (b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            )
            return io.BytesIO(response)

        def close(self):
            self.closed = True

    monkeypatch.setattr(diode.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(diode.socket, "socket", Socket)
    # Start with a direct route; the proxy test explicitly adds hostile settings.
    monkeypatch.setattr(diode.urllib.request, "getproxies", lambda: {})
    return state


@pytest.mark.parametrize("forbidden", ["127.0.0.1", "169.254.169.254", "10.0.0.1", "::1"])
def test_rebinding_never_connects_to_private_answer(network, forbidden):
    # Existing preflight checks see a public answer. The connection must either
    # reuse that address or reject the new forbidden answer before opening a socket.
    network.answers = lambda host, port: [PUBLIC if port is None else forbidden]
    ok, _ = diode._fetch("http://rebind.example/page")
    assert all(target[0] == PUBLIC for target in network.connections)
    if not network.connections:
        assert not ok


def test_public_connection_has_no_second_dns_lookup_and_preserves_host(network):
    def answers(host, port):
        connected_resolutions = [entry for entry in network.resolutions if entry[1] is not None]
        return [PUBLIC if len(connected_resolutions) <= 1 else "127.0.0.1"]

    network.answers = answers
    assert diode._fetch("http://public.example:8080/page?q=1") == (True, "ok")
    assert network.connections == [(PUBLIC, 8080)]
    assert len([entry for entry in network.resolutions if entry[1] is not None]) == 1
    assert b"Host: public.example:8080\r\n" in network.sent[0]
    assert network.sent[0].startswith(b"GET /page?q=1 HTTP/1.1\r\n")


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "::1"])
def test_redirect_connection_revalidates_actual_destination(network, address):
    network.responses = [
        b"HTTP/1.1 302 Found\r\nLocation: http://redirect.example/next\r\nContent-Length: 0\r\n\r\n"
    ]
    network.answers = lambda host, port: [
        address if host == "redirect.example" and port is not None else PUBLIC
    ]
    assert not diode._fetch("http://public.example/start")[0]
    assert network.connections == [(PUBLIC, 80)]


def test_public_redirect_and_ipv6_keep_url_and_host(network):
    network.responses = [
        b"HTTP/1.1 302 Found\r\nLocation: http://[2606:4700:4700::1111]:8080/end\r\n"
        b"Content-Length: 0\r\n\r\n"
    ]
    network.answers = lambda host, port: [PUBLIC_V6 if ":" in host else PUBLIC]
    with diode._make_opener().open("http://public.example/start", timeout=7) as response:
        assert response.read() == b"ok"
        assert response.geturl() == "http://[2606:4700:4700::1111]:8080/end"
    assert network.connections == [(PUBLIC, 80), (PUBLIC_V6, 8080, 0, 0)]
    assert b"Host: [2606:4700:4700::1111]:8080\r\n" in network.sent[1]


def test_mixed_public_private_answers_fail_before_any_connect(network):
    network.answers = [PUBLIC, "10.0.0.1"]
    with pytest.raises(diode.urllib.error.URLError):
        diode._make_opener().open("http://mixed.example/", timeout=7)
    assert network.connections == []


def test_failed_public_address_falls_back_only_within_validated_set(network):
    network.answers = [PUBLIC_V6, PUBLIC]
    network.fail = {PUBLIC_V6}
    assert diode._fetch("http://public.example/") == (True, "ok")
    assert network.connections == [(PUBLIC_V6, 80, 0, 0), (PUBLIC, 80)]
    assert all(sock.closed for sock in network.sockets)


def test_unexpected_peer_is_closed_before_request_is_sent(network):
    network.peer = ("127.0.0.1", 80)
    assert not diode._fetch("http://public.example/")[0]
    assert network.sent == []
    assert all(sock.closed for sock in network.sockets)


def test_environment_proxy_cannot_reroute_connection(network, monkeypatch):
    monkeypatch.setattr(
        diode.urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:9000"}
    )
    assert diode._fetch("http://public.example/") == (True, "ok")
    assert network.connections == [(PUBLIC, 80)]
    assert all(host == "public.example" for host, _ in network.resolutions)


def test_https_keeps_sni_and_certificate_verification(network, monkeypatch):
    seen = []

    def wrap(context, sock, *, server_hostname):
        seen.append((server_hostname, context.check_hostname, context.verify_mode))
        return sock

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    assert diode._fetch("https://public.example/page") == (True, "ok")
    assert network.connections == [(PUBLIC, 443)]
    assert seen == [("public.example", True, ssl.CERT_REQUIRED)]
    assert b"Host: public.example\r\n" in network.sent[0]


def test_tls_verification_failure_does_not_send_http(network, monkeypatch):
    def wrap(*args, **kwargs):
        raise ssl.SSLCertVerificationError("hostname mismatch")

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    assert not diode._fetch("https://public.example/")[0]
    assert network.sent == []
    assert all(sock.closed for sock in network.sockets)


def test_speech_uses_public_transport_and_still_refuses_redirect(network, monkeypatch):
    monkeypatch.setenv("ENABLE_SPEECH", "1")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", lambda self, sock, **kwargs: sock)
    network.responses = [
        b"HTTP/1.1 302 Found\r\nLocation: https://redirect.example/\r\nContent-Length: 0\r\n\r\n"
    ]
    assert diode._speak_request("hello") == (False, "speech error: status 302")
    assert network.connections == [(PUBLIC, 443)]
    assert all(host == "api.elevenlabs.io" for host, _ in network.resolutions)
    assert network.sent[0].startswith(b"POST /v1/text-to-speech/")
