import ipaddress
import socket
from typing import Any

import pytest

from app.exceptions import BlockedAddressError, InvalidURLError, SiteUnreachableError
from app.utils.validators import is_public_address, normalise_url, resolve_public_addresses


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("example.com", "https://example.com/"),
        ("  HTTP://Example.COM./About?x=1#top ", "http://example.com/About?x=1"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("www.example.com/path", "https://www.example.com/path"),
        ("https://bücher.de", "https://xn--bcher-kva.de/"),
    ],
)
def test_normalise_url(raw: str, expected: str) -> None:
    assert normalise_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "ftp://example.com",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://user:secret@example.com",
        "https://user@example.com",
        "https://example.com:8080",
        "https://example.com:99999",
        "https://exa mple.com",
        "https://example.com\\@127.0.0.1",
        "https://",
        "https://intranet",
    ],
)
def test_normalise_url_rejects_invalid(raw: str) -> None:
    with pytest.raises(InvalidURLError):
        normalise_url(raw)


def test_nonstandard_port_allowed_by_config() -> None:
    url = normalise_url("https://example.com:8443", allow_nonstandard_ports=True)
    assert url == "https://example.com:8443/"


@pytest.mark.parametrize(
    "raw",
    ["http://localhost", "http://foo.localhost", "http://metadata.google.internal", "db.local"],
)
def test_internal_host_names_are_blocked(raw: str) -> None:
    with pytest.raises(BlockedAddressError):
        normalise_url(raw)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.1.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.100.100.200",
        "100.64.0.1",
        "224.0.0.1",
        "240.0.0.1",
        "0.0.0.0",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "fd00:ec2::254",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "2002:7f00:1::",
        "64:ff9b::a00:1",
    ],
)
def test_non_public_addresses(address: str) -> None:
    assert not is_public_address(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses(address: str) -> None:
    assert is_public_address(ipaddress.ip_address(address))


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "::1"])
async def test_ip_literals_are_checked(host: str) -> None:
    with pytest.raises(BlockedAddressError):
        await resolve_public_addresses(host)


def fake_dns(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    def getaddrinfo(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        if not addresses:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (item, 443)) for item in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


async def test_resolves_public_host(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dns(monkeypatch, "93.184.216.34")
    assert await resolve_public_addresses("example.com") == ["93.184.216.34"]


@pytest.mark.parametrize("addresses", [("10.1.2.3",), ("93.184.216.34", "127.0.0.1")])
async def test_host_resolving_to_private_address_is_blocked(
    monkeypatch: pytest.MonkeyPatch, addresses: tuple[str, ...]
) -> None:
    fake_dns(monkeypatch, *addresses)
    with pytest.raises(BlockedAddressError):
        await resolve_public_addresses("sneaky.example.com")


async def test_unresolvable_host(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dns(monkeypatch)
    with pytest.raises(SiteUnreachableError):
        await resolve_public_addresses("missing.example.com")


@pytest.mark.parametrize("raw", ["http://2130706433", "http://0x7f000001", "http://127.1"])
async def test_obfuscated_ip_forms_never_reach_loopback(raw: str) -> None:
    with pytest.raises((InvalidURLError, BlockedAddressError, SiteUnreachableError)):
        host = normalise_url(raw).split("/")[2]
        await resolve_public_addresses(host)
