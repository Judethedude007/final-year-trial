"""Assembler and Verifier: size, checksum and repair of damaged segments (FR8)."""
import hashlib
import os

import httpx


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


async def repair(client: httpx.AsyncClient, url: str, validator: str | None, path,
                 size: int, block: int = 4 << 20) -> int:
    """A whole-file checksum cannot say WHERE the damage is. So fetch each block
    again, compare it with the disk and rewrite the ones that differ."""
    fixed = 0
    fd = os.open(path, os.O_RDWR)
    try:
        for start in range(0, size, block):
            end = min(start + block, size) - 1
            headers = {"Range": f"bytes={start}-{end}"}
            if validator:
                headers["If-Range"] = validator
            r = await client.get(url, headers=headers)
            if r.status_code != 206 or len(r.content) != end - start + 1:
                raise OSError(f"cannot re-fetch bytes {start}-{end}: HTTP {r.status_code}")
            if os.pread(fd, len(r.content), start) != r.content:
                os.pwrite(fd, r.content, start)
                fixed += 1
        os.fsync(fd)
    finally:
        os.close(fd)
    return fixed
