#!/usr/bin/env python3
"""Test web server with range support and built-in link shaping.

It serves a folder, and can limit speed and add delay per client subnet (one
subnet = one link) and per connection. The limits file is re-read while it runs,
so a link can be slowed in the middle of a download (scenario S3).

limits.json: {"10.10.1": {"mbit": 50, "delay_ms": 10}, "per_connection_mbit": 0, "ranges": true}
"""
import argparse
import email.utils
import json
import os
import re
import socket
import threading
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHUNK = 16 * 1024


class Shaper:
    """Shares one link's capacity between all connections that use it."""
    def __init__(self):
        self.lock, self.free_at = threading.Lock(), {}

    def wait(self, key, n, mbit):
        if not mbit:
            return
        with self.lock:
            now = time.monotonic()
            start = max(now, self.free_at.get(key, now))
            self.free_at[key] = start + n * 8 / (mbit * 1e6)
        time.sleep(max(0, self.free_at[key] - now))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    shaper = Shaper()

    def __init__(self, *args, root, limits, **kw):
        self.root, self.limits_file = root, limits
        super().__init__(*args, **kw)

    def limits(self):
        try:
            return json.loads(Path(self.limits_file).read_text())
        except (OSError, ValueError, TypeError):
            return {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.root / os.path.basename(self.path.split("?")[0])
        if not path.is_file():
            self.send_error(404)
            return
        limits = self.limits()
        subnet = self.client_address[0].rsplit(".", 1)[0]
        link = limits.get(subnet, {})
        st = path.stat()
        size, etag = st.st_size, f'"{st.st_size:x}-{st.st_mtime_ns:x}"'
        start, end, status = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if m and limits.get("ranges", True) and self.headers.get("If-Range", etag) == etag:
            start = int(m[1])
            end = min(int(m[2]) if m[2] else size - 1, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        time.sleep(link.get("delay_ms", 0) / 1000)
        self.send_response(status)
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", email.utils.formatdate(st.st_mtime, usegmt=True))
        if limits.get("ranges", True):
            self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 64 * 1024)
        own_free = time.monotonic()
        try:
            with path.open("rb") as f:
                f.seek(start)
                left = end - start + 1
                while left:
                    data = f.read(min(CHUNK, left))
                    limits = self.limits()
                    self.shaper.wait(subnet, len(data), limits.get(subnet, {}).get("mbit"))
                    cap = limits.get("per_connection_mbit")
                    if cap:
                        own_free = max(own_free, time.monotonic()) + len(data) * 8 / (cap * 1e6)
                        time.sleep(max(0, own_free - time.monotonic()))
                    self.wfile.write(data)
                    left -= len(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


def serve(root, host="0.0.0.0", port=8080, limits=None, mptcp=False):
    handler = partial(Handler, root=Path(root), limits=limits)
    if not mptcp:
        return Server((host, port), handler)
    httpd = Server((host, port), handler, bind_and_activate=False)
    httpd.socket.close()
    httpd.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM, 262)  # IPPROTO_MPTCP
    httpd.server_bind()
    httpd.server_activate()
    return httpd


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--limits")
    ap.add_argument("--mptcp", action="store_true", help="listen with Multipath TCP")
    a = ap.parse_args()
    serve(a.root, a.host, a.port, a.limits, a.mptcp).serve_forever()
