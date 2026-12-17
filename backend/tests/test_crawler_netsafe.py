"""SSRF guard: address classification, DNS validation and connection pinning."""

import ipaddress
import socket

import httpcore
import pytest

from app.crawler import netsafe
from app.crawler.fetch import FeedFetcher, FetchError
from app.crawler.netsafe import (
    PinnedNetworkBackend,
    UnsafeDestination,
    check_url_policy,
    is_public_address,
    resolve_public_addresses,
)
from tests.crawler_helpers import crawler_settings


@pytest.mark.parametrize(
    "addr",
    ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.0.10", "169.254.169.254", "100.64.0.1", "0.0.0.0",
     "224.0.0.1", "240.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fc00::1", "ff02::1",
     "::ffff:10.0.0.1", "::ffff:127.0.0.1", "2002:a00:1::", "64:ff9b::a00:1", "2001::1", "192.0.2.1", "198.18.0.1"],
)
def test_non_public_addresses(addr):
    assert not is_public_address(ipaddress.ip_address(addr))


@pytest.mark.parametrize("addr", ["93.184.215.14", "8.8.8.8", "2606:4700:4700::1111", "64:ff9b::808:808"])
def test_public_addresses(addr):
    assert is_public_address(ipaddress.ip_address(addr))


def fake_getaddrinfo(answers):
    def _getaddrinfo(host, port, *args, **kwargs):
        if host not in answers:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port))
                for a in answers[host]]
    return _getaddrinfo


def test_resolver_requires_all_addresses_public(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo({
        "good.example.com": ["93.184.215.14", "2606:4700:4700::1111"],
        "bad.example.com": ["93.184.215.14", "10.0.0.1"],
        "meta.example.com": ["169.254.169.254"],
    }))
    assert resolve_public_addresses("good.example.com", 443) == ["93.184.215.14", "2606:4700:4700::1111"]
    for host in ("bad.example.com", "meta.example.com"):
        with pytest.raises(UnsafeDestination):
            resolve_public_addresses(host, 443)
    with pytest.raises(netsafe.DnsResolutionError):
        resolve_public_addresses("missing.example.com", 443)


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost/", "http://db/", "http://x.internal/",
                                 "gopher://example.com/", "https://u:p@example.com/", "https://example.com:22/"])
def test_url_policy_rejects(url):
    with pytest.raises(UnsafeDestination):
        check_url_policy(url)


def test_url_policy_accepts_standard_ports():
    assert check_url_policy("https://example.com/feed") == ("example.com", 443)
    assert check_url_policy("http://example.com:8080/feed") == ("example.com", 8080)


def test_pinned_backend_connects_to_validated_ip_not_hostname(monkeypatch):
    connected = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        connected.append((host, port))
        return "stream"

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect)
    backend = PinnedNetworkBackend(lambda host, port: ["93.184.215.14"])
    assert backend.connect_tcp("news.example.com", 443) == "stream"
    assert connected == [("93.184.215.14", 443)]


def test_pinned_backend_blocks_private_answer_at_connect_time(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo({"rebind.example.com": ["10.0.0.9"]}))
    backend = PinnedNetworkBackend(resolve_public_addresses)
    with pytest.raises(UnsafeDestination):
        backend.connect_tcp("rebind.example.com", 443)


def test_dns_rebinding_between_check_and_connect_is_blocked(monkeypatch):
    """First lookup (policy check) is public, the second (connect) is private: the real pinned
    transport must refuse before any socket is opened."""
    answers = iter([["93.184.215.14"], ["127.0.0.1"]])

    def rebinding(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in next(answers)]

    def no_sockets(*args, **kwargs):
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket, "getaddrinfo", rebinding)
    monkeypatch.setattr(socket, "create_connection", no_sockets)
    fetcher = FeedFetcher(crawler_settings(rss_max_retries=0), sleep=lambda s: None)
    try:
        with pytest.raises(FetchError, match="unsafe destination"):
            fetcher.fetch("https://rebind.example.com/feed.xml")
    finally:
        fetcher.close()


def test_real_client_ignores_proxy_environment(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:3128")
    monkeypatch.setenv("ALL_PROXY", "http://10.0.0.1:3128")
    fetcher = FeedFetcher(crawler_settings())
    try:
        assert fetcher._client._trust_env is False
        assert isinstance(fetcher._client._transport, netsafe.PinnedTransport)
        assert fetcher._client._mounts == {}
    finally:
        fetcher.close()


def test_test_suite_cannot_reach_external_network():
    """conftest's guard: CI never depends on (or contacts) live websites."""
    s = socket.socket()
    try:
        with pytest.raises(RuntimeError, match="external network"):
            s.connect(("93.184.215.14", 443))
    finally:
        s.close()
