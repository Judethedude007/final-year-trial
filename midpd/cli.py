"""Command line: midpd get | resume | list | interfaces | serve"""
import argparse
import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .engine import Download
from .interfaces import DEFAULT, list_interfaces
from .scheduler import Settings
from .store import Store

HOME = Path(os.environ.get("MIDPD_HOME", "~/.midpd")).expanduser()


def filename_from(url: str) -> str:
    name = Path(unquote(urlsplit(url).path)).name
    return name if name not in ("", ".", "..") else "download.bin"


def show(e: dict) -> None:
    if not e.get("total_size"):
        return
    parts = "  ".join(f"{n} {v['speed'] * 8 / 1e6:6.1f} Mbit/s" for n, v in e.get("interfaces", {}).items())
    pct = 100 * e.get("bytes_done", 0) / e["total_size"]
    print(f"\r{pct:5.1f}%  {parts}  steals={e.get('steals', 0)}   ", end="", file=sys.stderr, flush=True)


async def run(store: Store, download_id: int, settings: Settings) -> int:
    try:
        row = await Download(store, download_id, settings, show).run()
    except asyncio.CancelledError:
        print(f"\nPaused. Continue with: midpd resume {download_id}", file=sys.stderr)
        return 130
    print(file=sys.stderr)
    if row["status"] != "completed":
        print(f"Failed: {row['error']}\nRetry with: midpd resume {download_id}", file=sys.stderr)
        return 1
    print(f"Saved {row['output']} in {row['elapsed']:.1f} s", file=sys.stderr)
    return 0


def add_tuning(p) -> None:
    p.add_argument("--workers", type=int, default=4, help="workers per interface")
    p.add_argument("--no-steal", action="store_true", help="fixed split, no work stealing")
    p.add_argument("--stall-timeout", type=float, default=5.0)


def main() -> None:
    ap = argparse.ArgumentParser(prog="midpd", description="Multi-interface download accelerator")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("get", help="download a file")
    g.add_argument("url")
    g.add_argument("-o", "--output")
    g.add_argument("-i", "--interfaces", default=DEFAULT, help="comma separated, e.g. wlan0,eth0")
    g.add_argument("--sha256", help="published checksum to verify against")
    add_tuning(g)
    r = sub.add_parser("resume", help="continue a paused or failed download")
    r.add_argument("id", type=int)
    add_tuning(r)
    sub.add_parser("list", help="download history")
    sub.add_parser("interfaces", help="show network interfaces")
    s = sub.add_parser("serve", help="start the API for the dashboard")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--downloads", default="downloads", help="folder the API may save into")
    a = ap.parse_args()

    if a.cmd == "interfaces":
        for i in list_interfaces():
            print(f"{i.name:12} {i.type:24} {i.source_ip:16} {'up' if i.up else 'down'}")
        return
    if a.cmd == "serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(HOME / "midpd.db", a.downloads), host="127.0.0.1", port=a.port)
        return
    store = Store(HOME / "midpd.db")
    if a.cmd == "list":
        for d in store.history():
            print(f"{d['id']:4}  {d['status']:10} {d['total_size'] or 0:>12}  {d['output']}")
        return
    settings = Settings(workers_per_interface=max(1, a.workers), steal=not a.no_steal,
                        stall_timeout=a.stall_timeout)
    if a.no_steal:
        settings.segments_per_worker = 1
    if a.cmd == "get":
        names = [n.strip() for n in a.interfaces.split(",") if n.strip()]
        output = Path(a.output or filename_from(a.url)).resolve()
        download_id = store.create(a.url, output, names, a.sha256)
    else:
        download_id = a.id
        if not store.get(download_id):
            sys.exit("no such download")
        if store.get(download_id)["status"] == "completed":
            sys.exit("that download already finished")
    try:
        sys.exit(asyncio.run(run(store, download_id, settings)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
