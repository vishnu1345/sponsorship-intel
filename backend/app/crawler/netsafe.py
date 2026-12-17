"""SSRF protection for outbound crawler requests.

Layers:
1. URL policy (every request and every redirect hop): http/https only, no credentials,
   public DNS names only (no IP literals, localhost, .local/.internal, single-label names),
   standard ports only.
2. DNS validation: every address a host resolves to must be public; one private/reserved
   address rejects the host (defeats mixed-record tricks).
3. Pinning: the HTTP transport's network backend re-resolves and re-validates at connect time
   and connects to the validated IP itself, so a DNS rebinding answer between check and
   connect cannot redirect the socket. TLS SNI and certificate checks still use the hostname.
Proxies from the environment are never used (trust_env=False).
"""

import ipaddress
import socket
import ssl
from collections.abc import Callable
from urllib.parse import urlsplit

import certifi
import httpcore
import httpx

from app.normalization import normalize_url

ALLOWED_PORTS = frozenset({80, 443, 8080, 8443})
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_DEFAULT_PORT = {"http": 80, "https": 443}

Resolver = Callable[[str, int], list[str]]


class UnsafeDestination(Exception):
    """The URL or the address it resolves to is not allowed. Permanent; never retried."""


class DnsResolutionError(Exception):
    """The host could not be resolved (possibly transient)."""


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def is_public_address(ip: IPAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public_address(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return is_public_address(ip.sixtofour)
        if ip.teredo is not None:
            return False
        if ip in _NAT64:
            return is_public_address(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return ip.is_global and not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
    )


def resolve_public_addresses(host: str, port: int) -> list[str]:
    """Resolve `host` and return its addresses only if ALL are public."""
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if not is_public_address(literal):
            raise UnsafeDestination("destination address is not public")
        return [str(literal)]
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise DnsResolutionError(f"DNS resolution failed ({type(exc).__name__})") from None
    addresses: list[str] = []
    for info in infos:
        addr = str(info[4][0]).split("%", 1)[0]
        if addr not in addresses:
            addresses.append(addr)
    if not addresses:
        raise DnsResolutionError("DNS resolution returned no addresses")
    for addr in addresses:
        if not is_public_address(ipaddress.ip_address(addr)):
            raise UnsafeDestination("host resolves to a non-public address")
    return addresses


def check_url_policy(url: str) -> tuple[str, int]:
    """Validate a URL for fetching; returns (host, port). Raises UnsafeDestination."""
    try:
        normalize_url(url)  # http(s) only, no credentials/whitespace, public DNS name, no IP literal
    except ValueError as exc:
        raise UnsafeDestination(str(exc)) from None
    parts = urlsplit(url)
    port = parts.port or _DEFAULT_PORT[parts.scheme.lower()]
    if port not in ALLOWED_PORTS:
        raise UnsafeDestination(f"port {port} is not allowed")
    return (parts.hostname or "", port)


class PinnedNetworkBackend(httpcore.SyncBackend):
    """Resolves + validates at connect time and connects to the validated IP literal."""

    def __init__(self, resolver: Resolver) -> None:
        self._resolver = resolver

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # type: ignore[override]
        try:
            addresses = self._resolver(host, port)
        except DnsResolutionError as exc:
            raise httpcore.ConnectError(str(exc)) from None
        last_error: Exception | None = None
        for address in addresses:
            try:
                return super().connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                           socket_options=socket_options)
            except httpcore.ConnectError as exc:
                last_error = exc
        raise last_error or httpcore.ConnectError("no address could be connected")

    def connect_unix_socket(self, *args, **kwargs):  # type: ignore[override]
        raise UnsafeDestination("unix sockets are not allowed")


class PinnedTransport(httpx.HTTPTransport):
    """httpx transport whose connection pool uses PinnedNetworkBackend. TLS verification is
    always on (certifi CA bundle, hostname checking); environment proxies are ignored."""

    def __init__(self, resolver: Resolver = resolve_public_addresses) -> None:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        super().__init__(verify=ssl_context, trust_env=False, http1=True, http2=False, retries=0)
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            max_connections=10,
            max_keepalive_connections=5,
            keepalive_expiry=5.0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=PinnedNetworkBackend(resolver),
        )

