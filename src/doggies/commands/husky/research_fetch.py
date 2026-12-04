"""Confined stdio tool that returns a bounded excerpt from a public HTTPS page."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from urllib.request import getproxies, proxy_bypass

import certifi
import httpx


def fetch_page(url: str) -> dict[str, str | int]:
    """Read a text response from one public origin. Redirects require a new request."""
    target = httpx.URL(url)
    if target.scheme != "https" or not target.host or target.userinfo or target.port not in (None, 443):
        raise ValueError("A public HTTPS URL on port 443 is required")
    proxies = getproxies()
    if (proxies.get("https") or proxies.get("all")) and not proxy_bypass(target.host):
        raise ValueError("Public destination verification is unavailable through the configured proxy")
    # Pin the actual peer to a validated IPv4 address. TLS still authenticates the original hostname.
    peers = socket.getaddrinfo(target.host, 443, socket.AF_INET, socket.SOCK_STREAM)
    addresses = [ipaddress.IPv4Address(str(peer[4][0])) for peer in peers]
    if not addresses or any(not addr.is_global or addr.is_multicast for addr in addresses):
        raise ValueError("The destination must resolve to public addresses")
    host = target.raw_host.decode("ascii")
    tls = ssl.create_default_context()
    tls.load_verify_locations(cafile=certifi.where())
    with httpx.Client(trust_env=False, verify=tls, timeout=10) as client:
        with client.stream(
            "GET",
            target.copy_with(host=str(addresses[0])),
            headers={"Host": host, "Accept-Encoding": "identity"},
            extensions={"sni_hostname": host},
        ) as response:
            response.raise_for_status()
            media_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if not (media_type.startswith("text/") or media_type in ("application/xhtml+xml", "application/json")):
                raise ValueError("This source did not return text")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("This source requires content encoding")
            excerpt = bytearray()
            for chunk in response.iter_raw():
                excerpt.extend(chunk[: 32_768 - len(excerpt)])
                if len(excerpt) == 32_768:
                    break
            body = excerpt.decode(response.charset_encoding or "utf-8", errors="replace")
            if not body.strip():
                raise ValueError("This source returned an empty body")
            return {"url": url, "status": response.status_code, "body": body}


def main() -> None:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    server = FastMCP("doggies_research")
    server.tool(annotations=ToolAnnotations(readOnlyHint=True))(fetch_page)
    server.run()


if __name__ == "__main__":
    main()
