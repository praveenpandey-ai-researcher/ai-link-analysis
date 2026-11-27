import socket
from typing import Any

import pytest

PUBLIC_IP = "93.184.216.34"
PRIVATE_HOSTS = {"internal.example.com": "10.0.0.7", "rebind.example.com": "127.0.0.1"}


@pytest.fixture(autouse=True)
def offline_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests off the real network: every host resolves to a fixed address."""

    def getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        address = PRIVATE_HOSTS.get(host, PUBLIC_IP)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 443))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
