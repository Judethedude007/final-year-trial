"""Range Probe: ask the server for size, range support and validators (FR3)."""
from dataclasses import dataclass

import httpx


class ProbeError(Exception):
    pass


@dataclass
class ProbeResult:
    size: int | None
    ranges: bool
    etag: str | None
    last_modified: str | None

    @property
    def validator(self) -> str | None:
        """Value for If-Range. Weak ETags (W/...) are not allowed there."""
        if self.etag and not self.etag.startswith("W/"):
            return self.etag
        return self.last_modified


async def probe(client: httpx.AsyncClient, url: str) -> ProbeResult:
    """A one-byte GET is more reliable than HEAD: 206 proves that ranges work."""
    async with client.stream("GET", url, headers={"Range": "bytes=0-0"}) as r:
        etag, modified = r.headers.get("etag"), r.headers.get("last-modified")
        if r.status_code == 206:
            total = r.headers.get("content-range", "").rpartition("/")[2]
            if total.isdigit():
                return ProbeResult(int(total), True, etag, modified)
            return ProbeResult(None, False, etag, modified)
        if r.status_code == 200:
            length = r.headers.get("content-length", "")
            return ProbeResult(int(length) if length.isdigit() else None, False, etag, modified)
        if r.status_code == 416:  # empty file
            return ProbeResult(0, False, etag, modified)
        raise ProbeError(f"server answered HTTP {r.status_code}")
