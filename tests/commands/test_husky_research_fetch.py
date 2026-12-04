"""Public source retrieval at the HTTP transport boundary."""

import socket

import httpx
import pytest

from doggies.commands.husky import research_fetch


def test_fetch_public_page_pins_peer_and_verifies_tls_name(monkeypatch):
    monkeypatch.setattr(research_fetch, "getproxies", lambda: {})
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [(None, None, None, None, ("8.8.8.8", 443))])

    def respond(transport, req):
        assert req.url.host == "8.8.8.8"
        assert req.headers["Host"] == req.extensions["sni_hostname"] == "example.com"
        assert req.url.path == "/article"
        return httpx.Response(200, headers={"Content-Type": "text/plain"}, stream=httpx.ByteStream(b"source"))

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    url = "https://example.com/article"
    assert research_fetch.fetch_page(url) == {"url": url, "status": 200, "body": "source"}


@pytest.mark.parametrize("peer", ["127.0.0.1", "10.0.0.2", "169.254.1.1", "224.0.0.1"])
def test_nonpublic_peers_are_rejected_before_connect(monkeypatch, peer):
    monkeypatch.setattr(research_fetch, "getproxies", lambda: {})
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [(None, None, None, None, (peer, 443))])
    with pytest.raises(ValueError, match="public addresses"):
        research_fetch.fetch_page("https://example.com/")
