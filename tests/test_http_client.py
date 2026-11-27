import httpcore
import httpx
import pytest
import respx

from app.exceptions import (
    BlockedAddressError,
    FetchTimeoutError,
    InvalidURLError,
    SiteUnreachableError,
    UnsupportedContentError,
)
from app.utils.http_client import PublicOnlyNetworkBackend, build_http_client, fetch_html

HTML = {"content-type": "text/html; charset=utf-8"}


async def fetch(url: str, **overrides: object) -> object:
    options: dict[str, object] = {"max_bytes": 10_000, "max_redirects": 5, "total_timeout": 5}
    options.update(overrides)
    async with build_http_client(user_agent="test", timeout_seconds=5) as client:
        return await fetch_html(client, url, **options)  # type: ignore[arg-type]


@respx.mock
async def test_follows_redirects_and_reports_final_url() -> None:
    respx.get("https://example.com/").respond(301, headers={"location": "/home"})
    respx.get("https://example.com/home").respond(
        302, headers={"location": "https://www.example.com/"}
    )
    respx.get("https://www.example.com/").respond(200, headers=HTML, text="<h1>Hi</h1>")

    page = await fetch("https://example.com/")

    assert page.final_url == "https://www.example.com/"  # type: ignore[attr-defined]
    assert page.redirects == 2  # type: ignore[attr-defined]
    assert page.content == b"<h1>Hi</h1>"  # type: ignore[attr-defined]


@respx.mock
async def test_redirect_to_private_address_is_blocked() -> None:
    respx.get("https://example.com/").respond(302, headers={"location": "http://169.254.169.254/"})
    with pytest.raises(BlockedAddressError):
        await fetch("https://example.com/")


@respx.mock
async def test_redirect_to_host_resolving_privately_is_blocked() -> None:
    respx.get("https://example.com/").respond(
        302, headers={"location": "https://internal.example.com/admin"}
    )
    with pytest.raises(BlockedAddressError):
        await fetch("https://example.com/")


@respx.mock
async def test_redirect_to_unsupported_scheme_is_rejected() -> None:
    respx.get("https://example.com/").respond(302, headers={"location": "file:///etc/passwd"})
    with pytest.raises(InvalidURLError):
        await fetch("https://example.com/")


@respx.mock
async def test_too_many_redirects() -> None:
    respx.get("https://example.com/a").respond(302, headers={"location": "/b"})
    respx.get("https://example.com/b").respond(302, headers={"location": "/a"})
    with pytest.raises(SiteUnreachableError, match="Too many redirects"):
        await fetch("https://example.com/a", max_redirects=3)


@respx.mock
async def test_body_is_capped() -> None:
    respx.get("https://example.com/").respond(200, headers=HTML, content=b"x" * 5000)
    page = await fetch("https://example.com/", max_bytes=1000)
    assert len(page.content) == 1000  # type: ignore[attr-defined]
    assert page.truncated  # type: ignore[attr-defined]


@respx.mock
async def test_non_html_content_is_rejected() -> None:
    respx.get("https://example.com/file").respond(
        200, headers={"content-type": "application/pdf"}, content=b"%PDF"
    )
    with pytest.raises(UnsupportedContentError):
        await fetch("https://example.com/file")


@respx.mock
async def test_error_statuses_are_returned_for_inspection() -> None:
    respx.get("https://example.com/").respond(403, headers=HTML, text="denied")
    page = await fetch("https://example.com/")
    assert page.status_code == 403  # type: ignore[attr-defined]


@respx.mock
async def test_timeout_maps_to_fetch_timeout() -> None:
    respx.get("https://example.com/").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(FetchTimeoutError):
        await fetch("https://example.com/")


@respx.mock
async def test_connection_error_maps_to_unreachable() -> None:
    respx.get("https://example.com/").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(SiteUnreachableError):
        await fetch("https://example.com/")


class RecordingBackend(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.connected_to: list[str] = []

    async def connect_tcp(self, host: str, port: int, **kwargs: object) -> httpcore.AsyncNetworkStream:
        self.connected_to.append(host)
        raise httpcore.ConnectError("not really connecting in tests")


async def test_backend_connects_to_vetted_ip_not_hostname() -> None:
    inner = RecordingBackend()
    backend = PublicOnlyNetworkBackend(inner)
    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("example.com", 443)
    assert inner.connected_to == ["93.184.216.34"]


async def test_backend_blocks_dns_rebinding_at_connect_time() -> None:
    inner = RecordingBackend()
    backend = PublicOnlyNetworkBackend(inner)
    with pytest.raises(BlockedAddressError):
        await backend.connect_tcp("rebind.example.com", 443)
    assert inner.connected_to == []


async def test_client_uses_safe_backend() -> None:
    async with build_http_client(user_agent="test", timeout_seconds=5) as client:
        pool = client._transport._pool  # type: ignore[attr-defined]
        assert isinstance(pool._network_backend, PublicOnlyNetworkBackend)
