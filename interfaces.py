"""Interface Manager: find network interfaces and bind a connection to one (FR2, FR5)."""
import asyncio
import json
import socket
import subprocess
from dataclasses import dataclass

import anyio
import httpcore
import httpx
from httpcore._backends.anyio import AnyIOStream

DEFAULT = "default"  # no binding: use the operating system's normal route


@dataclass
class Interface:
    name: str
    type: str
    source_ip: str | None
    up: bool


def _kind(name: str) -> str:
    if name.startswith(("wl", "wifi")):
        return "Wi-Fi"
    if name.startswith(("usb", "rndis", "enx")):
        return "USB tethering / adapter"
    if name.startswith(("eth", "en")):
        return "Ethernet"
    return "Other"


def list_interfaces() -> list[Interface]:
    """Interfaces that have an IPv4 address, read with the iproute2 `ip` command."""
    out = subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True,
                         text=True, check=True).stdout
    found = []
    for link in json.loads(out):
        name = link.get("ifname")
        if not name or name == "lo":
            continue
        ips = [a["local"] for a in link.get("addr_info", []) if a.get("family") == "inet"]
        if ips:
            up = "UP" in link.get("flags", []) and link.get("operstate") != "DOWN"
            found.append(Interface(name, _kind(name), ips[0], up))
    return found


def check_names(names: list[str]) -> None:
    real = [n for n in names if n != DEFAULT]
    if not real:
        return
    known = {i.name for i in list_interfaces()}
    missing = [n for n in real if n not in known]
    if missing:
        raise ValueError(f"unknown interface(s): {', '.join(missing)}. Available: {', '.join(sorted(known))}")


class BoundBackend(httpcore.AnyIOBackend):
    """Binds every socket to one interface BEFORE it connects.

    httpx's own `socket_options` are applied after the connection is made, which
    is too late: the handshake would already have used the default route.
    """
    def __init__(self, interface: str):
        self.device = interface.encode() + b"\0"

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(timeout):
                addresses = await loop.getaddrinfo(host, port, family=socket.AF_INET,
                                                   type=socket.SOCK_STREAM)
                error: OSError = OSError(f"no IPv4 address for {host}")
                for family, kind, proto, _, address in addresses:
                    sock = socket.socket(family, kind, proto)
                    try:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, self.device)
                        sock.setblocking(False)
                        await loop.sock_connect(sock, address)
                        return AnyIOStream(await anyio.abc.SocketStream.from_socket(sock))
                    except OSError as exc:
                        sock.close()
                        error = exc
                    except BaseException:
                        sock.close()
                        raise
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(str(exc)) from exc
        except OSError as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        raise httpcore.ConnectError(str(error))


def make_client(interface: str = DEFAULT, timeout: float = 15.0) -> httpx.AsyncClient:
    """An HTTP/1.1 client whose connections leave through `interface`."""
    kwargs = {}
    if interface != DEFAULT:
        transport = httpx.AsyncHTTPTransport()
        transport._pool._network_backend = BoundBackend(interface)  # no public hook in httpx
        kwargs["transport"] = transport
    return httpx.AsyncClient(
        **kwargs,
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
        # Compression would change byte offsets, so always ask for the raw file.
        headers={"Accept-Encoding": "identity", "User-Agent": "MIDPD/1.0"},
    )
