"""Outbound HTTP with SSRF protection.

Two layers:
1. Every URL (including each redirect target) is normalised and its host resolved and
   checked before a request is made. This gives clear errors early.
2. The connection pool uses a network backend that re-resolves and re-checks the host at
   connect time and connects to the vetted IP. This closes the DNS-rebinding gap where a
   host resolves to a public IP during validation and a private one moments later.
"""

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from app.exceptions import FetchTimeoutError, SiteUnreachableError, UnsupportedContentError
from app.utils.validators import DEFAULT_PORTS, normalise_url, resolve_public_addresses

logger = logging.getLogger(__name__)

REDIRECT_STATUSES = {301, 302, 303, 307, 308}
HTML_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}


class PublicOnlyNetworkBackend(httpcore.AsyncNetworkBackend):
    """Network backend that only opens TCP connections to public IP addresses."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend | None = None) -> None:
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        addresses = await resolve_public_addresses(host, port)
        last_error: Exception | None = None
        for address in addresses:
            try:
                # TLS SNI and certificate checks still use the original host name,
                # because httpcore passes it separately when starting TLS.
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix socket connections are not allowed.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def build_http_client(*, user_agent: str, timeout_seconds: float) -> httpx.AsyncClient:
    transport = httpx.AsyncHTTPTransport(retries=0)
    pool = getattr(transport, "_pool", None)
    if pool is None or not hasattr(pool, "_network_backend"):
        # httpx does not expose the backend publicly; fail loudly if its internals change
        # rather than silently losing the connect-time check.
        raise RuntimeError("Unsupported httpx version: cannot install the SSRF-safe backend.")
    pool._network_backend = PublicOnlyNetworkBackend()

    return httpx.AsyncClient(
        transport=transport,
        follow_redirects=False,
        trust_env=False,  # ignore proxy env vars, which would bypass the connect-time check
        timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 5.0)),
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
            "Accept-Language": "en-US,en;q=0.8",
        },
    )


@dataclass(frozen=True)
class FetchedPage:
    requested_url: str
    final_url: str
    status_code: int
    headers: httpx.Headers
    content: bytes
    encoding: str | None
    truncated: bool
    redirects: int

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()


async def fetch_html(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int,
    max_redirects: int,
    total_timeout: float,
    allow_nonstandard_ports: bool = False,
) -> FetchedPage:
    """GET a page, validating each redirect hop and capping the body size.

    Non-2xx responses are returned (not raised) so callers can inspect block pages.
    A 2xx response that is clearly not HTML raises UnsupportedContentError before the
    body is downloaded.
    """
    try:
        async with asyncio.timeout(total_timeout):
            return await _fetch(client, url, max_bytes, max_redirects, allow_nonstandard_ports)
    except TimeoutError as exc:
        raise FetchTimeoutError(f"Timed out fetching {url}.") from exc
    except httpx.TimeoutException as exc:
        raise FetchTimeoutError(f"Timed out fetching {url}.") from exc
    except httpx.TransportError as exc:
        raise SiteUnreachableError(f"Could not connect to {url}: {type(exc).__name__}.") from exc


async def _fetch(
    client: httpx.AsyncClient,
    url: str,
    max_bytes: int,
    max_redirects: int,
    allow_nonstandard_ports: bool,
) -> FetchedPage:
    current = normalise_url(url, allow_nonstandard_ports=allow_nonstandard_ports)
    for hop in range(max_redirects + 1):
        parts = urlsplit(current)
        await resolve_public_addresses(parts.hostname or "", parts.port or DEFAULT_PORTS[parts.scheme])

        async with client.stream("GET", current) as response:
            location = response.headers.get("location")
            if response.status_code in REDIRECT_STATUSES and location:
                target = normalise_url(
                    urljoin(current, location), allow_nonstandard_ports=allow_nonstandard_ports
                )
                logger.debug("redirect %s -> %s", current, target)
                current = target
                continue

            page_headers = response.headers
            content_type = page_headers.get("content-type", "").split(";")[0].strip().lower()
            if response.is_success and content_type and content_type not in HTML_CONTENT_TYPES:
                raise UnsupportedContentError(
                    f"Expected an HTML page but the site returned '{content_type}'."
                )
            body, truncated = await _read_capped(response, max_bytes)
            return FetchedPage(
                requested_url=url,
                final_url=current,
                status_code=response.status_code,
                headers=page_headers,
                content=body,
                encoding=response.charset_encoding,
                truncated=truncated,
                redirects=hop,
            )

    raise SiteUnreachableError(f"Too many redirects (more than {max_redirects}).")


async def _read_capped(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    # Keep the first max_bytes rather than failing: the head of an HTML document holds
    # most of what the analysis needs.
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        remaining = max_bytes - size
        if len(chunk) >= remaining:
            chunks.append(chunk[:remaining])
            return b"".join(chunks), True
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks), False
