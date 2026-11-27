import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlsplit, urlunsplit

from app.exceptions import BlockedAddressError, InvalidURLError, SiteUnreachableError

MAX_URL_LENGTH = 2048
DEFAULT_PORTS = {"http": 80, "https": 443}
BLOCKED_HOSTNAMES = {"localhost", "metadata", "metadata.google.internal"}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Cloud metadata endpoints. Most are already non-global, but they are listed explicitly
# so the block does not depend on how the ipaddress module classifies them.
METADATA_ADDRESSES: frozenset[IPAddress] = frozenset(
    ipaddress.ip_address(value)
    for value in ("169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254")
)
NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")

_SCHEME_WITHOUT_SLASHES = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d)")
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9_-]{1,63}(?<!-)$")


def normalise_url(raw_url: str, *, allow_nonstandard_ports: bool = False) -> str:
    """Return a canonical http(s) URL or raise InvalidURLError.

    This is a syntax check only. Address checks happen in resolve_public_addresses,
    which must run for the initial URL and for every redirect target.
    """
    url = raw_url.strip()
    if not url:
        raise InvalidURLError("URL must not be empty.")
    if len(url) > MAX_URL_LENGTH:
        raise InvalidURLError(f"URL is longer than {MAX_URL_LENGTH} characters.")
    if any(char.isspace() or ord(char) < 32 for char in url) or "\\" in url:
        raise InvalidURLError("URL contains whitespace or illegal characters.")
    if "://" not in url:
        if _SCHEME_WITHOUT_SLASHES.match(url):
            raise InvalidURLError("Only http and https URLs are supported.")
        url = f"https://{url.lstrip('/')}"

    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise InvalidURLError("URL could not be parsed.") from exc

    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise InvalidURLError("Only http and https URLs are supported.")
    if parts.username is not None or parts.password is not None:
        raise InvalidURLError("URLs containing credentials are not allowed.")
    if port is not None and port != DEFAULT_PORTS[scheme] and not allow_nonstandard_ports:
        raise InvalidURLError("Non-standard ports are not allowed.")

    host = _normalise_host(parts.hostname)
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def _normalise_host(hostname: str | None) -> str:
    if not hostname:
        raise InvalidURLError("URL must include a host name.")
    host = hostname.rstrip(".").lower()
    if _parse_ip(host) is not None:
        return host
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise InvalidURLError("Host name is not valid.") from exc
    if host in BLOCKED_HOSTNAMES or host.endswith(BLOCKED_SUFFIXES):
        raise BlockedAddressError("Requests to internal host names are not allowed.")
    labels = host.split(".")
    # Shorthand IPv4 forms such as 127.1 or 0x7f.1 are resolved by the OS as IPs.
    # No real TLD is numeric, so refuse them instead of relying on the resolver.
    if labels[-1].isdigit() or labels[-1].startswith("0x"):
        raise InvalidURLError("Non-standard IP address notation is not allowed.")
    if len(labels) < 2 or not all(_HOST_LABEL.match(label) for label in labels):
        raise InvalidURLError("URL must use a fully qualified domain name.")
    return host


def _parse_ip(value: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def is_public_address(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        # IPv4 addresses can be smuggled inside IPv6, so check the embedded address.
        embedded = address.ipv4_mapped or address.sixtofour
        if embedded is None and address in NAT64_PREFIX:
            embedded = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public_address(embedded)
    if address in METADATA_ADDRESSES:
        return False
    return address.is_global and not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


async def resolve_public_addresses(host: str, port: int = 443) -> list[str]:
    """Resolve a host and return its addresses, refusing any non-public result."""
    literal = _parse_ip(host)
    addresses: list[IPAddress]
    if literal is not None:
        addresses = [literal]
    else:
        loop = asyncio.get_running_loop()
        try:
            records = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError) as exc:
            raise SiteUnreachableError(f"Could not resolve host '{host}'.") from exc
        addresses = [ipaddress.ip_address(str(record[4][0]).split("%")[0]) for record in records]

    if not addresses:
        raise SiteUnreachableError(f"Could not resolve host '{host}'.")
    # A single private record is enough to refuse the host.
    if not all(is_public_address(address) for address in addresses):
        raise BlockedAddressError("The URL points to a private or restricted network address.")
    return list(dict.fromkeys(str(address) for address in addresses))
