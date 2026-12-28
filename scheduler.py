"""Interface-Aware Scheduler with virtual representations and work stealing (FR5, FR6).

Everything runs in one asyncio event loop. Code between two `await`s cannot be
interrupted, so changing a segment's end is atomic and needs no lock.
"""
import asyncio
import os
import time
from collections import deque
from dataclasses import dataclass, field

import httpx

from .interfaces import make_client
from .planner import Segment


class FileChanged(Exception):
    """The file on the server is no longer the one we started with."""


class DownloadFailed(Exception):
    pass


class TransferError(Exception):
    pass


@dataclass
class Settings:
    workers_per_interface: int = 4
    segments_per_worker: int = 4
    min_segment: int = 1 << 20      # smallest piece in the initial plan
    min_steal: int = 128 * 1024     # smallest piece worth taking from a slower worker
    interval: float = 0.5           # seconds between speed samples
    alpha: float = 0.3              # EWMA weight of the newest sample
    stall_timeout: float = 5.0
    steal: bool = True              # False = fixed split baseline
    steal_min_seconds: float = 0.5  # do not steal work that will finish sooner than this
    max_failures: int = 5           # consecutive failures before a worker gives up
    save_every: float = 1.0


@dataclass(eq=False)
class Worker:
    """A virtual representation (VR): one asyncio task bound to one interface."""
    id: int
    interface: str
    segment: Segment | None = None
    task: asyncio.Task | None = None
    attempt: asyncio.Task | None = None
    speed: float = 0.0
    window: int = 0
    last_data: float = field(default_factory=time.monotonic)
    failures: int = 0
    dead: bool = False
    stalled: bool = False


class Scheduler:
    def __init__(self, url: str, validator: str | None, size: int, fd: int,
                 segments: list[Segment], interfaces: list[str], settings: Settings,
                 on_save, on_progress):
        self.url, self.validator, self.size, self.fd = url, validator, size, fd
        self.segments, self.settings = segments, settings
        self.on_save, self.on_progress = on_save, on_progress
        self.queue = deque(s for s in segments if s.status != "done" and s.remaining)
        # Alternate interfaces so that each one gets work from the start.
        self.workers = [Worker(i, interfaces[i % len(interfaces)])
                        for i in range(len(interfaces) * settings.workers_per_interface)]
        self.iface_seen = {i: time.monotonic() for i in interfaces}
        self.suspect: set[str] = set()      # links that have stopped delivering
        self.done_bytes = size - sum(s.remaining for s in segments if s.status != "done")
        self.iface_bytes = {i: 0 for i in interfaces}
        self.wasted = 0
        self.steals = 0
        self.stalls = 0
        self.last_error = ""
        self.fatal: Exception | None = None

    # ------------------------------------------------------------------ work
    def _next_segment(self, worker: Worker) -> Segment | None:
        # A failing link gets one worker to probe it, so it cannot hoard work.
        if worker.interface in self.suspect and any(
                w.segment and w.interface == worker.interface for w in self.workers):
            return None
        if self.queue:
            return self.queue.popleft()
        return self._steal(worker) if self.settings.steal else None

    def _steal(self, thief: Worker) -> Segment | None:
        """Cut the segment that would finish last, in proportion to the two speeds."""
        smallest = self.settings.min_steal

        def eta(w):
            return w.segment.remaining / max(w.speed, 1.0)

        def quiet(w):   # no bytes for a while: take everything it still holds
            return time.monotonic() - w.last_data > max(1.0, self.settings.stall_timeout / 3)

        def worthwhile(w):
            if w is thief or not w.segment or w.segment.remaining <= 0:
                return False
            if quiet(w):
                return True
            if w.segment.remaining < smallest:
                return False
            if eta(w) < self.settings.steal_min_seconds:
                return False
            # A slow thief must not take work that the owner would finish first.
            return thief.speed == 0 or smallest / thief.speed < eta(w)

        victims = [w for w in self.workers if worthwhile(w)]
        if not victims:
            return None
        victim = max(victims, key=eta)
        seg = victim.segment
        total = victim.speed + thief.speed
        share = victim.speed / total if total > 0 else 0.5
        keep = int(seg.remaining * share)
        keep = max(0, min(keep, seg.remaining - smallest))     # thief gets a useful piece
        if quiet(victim):
            keep = 0
        stolen = Segment(seg.pos + keep, seg.end, seg.pos + keep)
        seg.end = stolen.start - 1
        self.segments.append(stolen)
        self.steals += 1
        return stolen

    async def _fetch(self, client: httpx.AsyncClient, worker: Worker, seg: Segment) -> None:
        start, end = seg.pos, seg.end
        headers = {"Range": f"bytes={start}-{end}"}
        if self.validator:
            headers["If-Range"] = self.validator
        async with client.stream("GET", self.url, headers=headers) as r:
            if r.status_code == 200 and self.validator:
                raise FileChanged("server sent the whole file instead of the range")
            if r.status_code != 206:
                raise TransferError(f"HTTP {r.status_code}")
            content_range = r.headers.get("content-range", "")
            if content_range != f"bytes {start}-{end}/{self.size}":
                if content_range.rpartition("/")[2] != str(self.size):
                    raise FileChanged("file size changed")
                raise TransferError(f"unexpected Content-Range: {content_range}")
            async for chunk in r.aiter_raw():
                allowed = seg.end - seg.pos + 1          # seg.end may have been lowered
                part = chunk[:max(0, allowed)]
                view = memoryview(part)
                offset = seg.pos
                while view:                              # pwrite may write less than asked
                    n = os.pwrite(self.fd, view, offset)
                    view, offset = view[n:], offset + n
                seg.pos += len(part)
                self.done_bytes += len(part)
                self.iface_bytes[worker.interface] += len(part)
                self.wasted += len(chunk) - len(part)
                worker.window += len(part)
                self.iface_seen[worker.interface] = time.monotonic()
                self.suspect.discard(worker.interface)
                worker.last_data = time.monotonic()
                if seg.pos > seg.end:
                    return                               # closing the stream drops the rest
        if seg.pos <= seg.end:
            raise TransferError("connection closed early")

    async def _run_worker(self, worker: Worker) -> None:
        async with make_client(worker.interface, timeout=self.settings.stall_timeout * 2) as client:
            while self.done_bytes < self.size and not self.fatal:
                seg = self._next_segment(worker)
                if seg is None:
                    await asyncio.sleep(0.05)
                    continue
                seg.status, seg.worker, seg.interface = "active", worker.id, worker.interface
                worker.segment, worker.last_data, worker.stalled = seg, time.monotonic(), False
                worker.attempt = asyncio.create_task(self._fetch(client, worker, seg))
                try:
                    await asyncio.wait([worker.attempt])
                finally:
                    if not worker.attempt.done():        # we were cancelled (pause)
                        worker.attempt.cancel()
                        await asyncio.wait([worker.attempt])
                error = None
                if not worker.attempt.cancelled():
                    error = worker.attempt.exception()
                worker.segment = None
                if isinstance(error, FileChanged):
                    self.fatal = error
                    return
                if isinstance(error, OSError) and not isinstance(error, ConnectionError):
                    self.fatal = DownloadFailed(f"cannot write the file: {error}")
                    return
                if seg.pos > seg.end:
                    seg.status, worker.failures = "done", 0
                    continue
                # Stalled or failed: give the remaining range to someone else.
                seg.status, seg.worker = "pending", -1
                seg.retries += 1
                self.queue.appendleft(seg)
                if time.monotonic() - self.iface_seen[worker.interface] > 1.0:
                    self.suspect.add(worker.interface)
                worker.failures += 1
                worker.speed = 0.0
                self.last_error = f"{worker.interface}: " + ("stalled" if worker.stalled else repr(error))
                if worker.failures >= self.settings.max_failures:
                    worker.dead = True
                    return
                await asyncio.sleep(min(0.25 * 2 ** worker.failures, 5.0))

    # ------------------------------------------------------------ monitoring
    def _sample(self, seconds: float) -> None:
        now, a = time.monotonic(), self.settings.alpha
        for w in self.workers:
            sample = w.window / seconds
            w.window = 0
            if w.segment:
                w.speed = sample if w.speed == 0 else a * sample + (1 - a) * w.speed
                if now - w.last_data > self.settings.stall_timeout and w.attempt and not w.attempt.done():
                    w.stalled = True
                    self.stalls += 1
                    w.attempt.cancel()

    def snapshot(self) -> dict:
        per_iface = {i: 0.0 for i in self.iface_bytes}
        for w in self.workers:
            if w.segment:
                per_iface[w.interface] += w.speed
        return {
            "bytes_done": self.done_bytes, "total_size": self.size,
            "speed": sum(per_iface.values()),
            "interfaces": {i: {"speed": s, "bytes": self.iface_bytes[i]} for i, s in per_iface.items()},
            "workers": [{"id": w.id, "interface": w.interface, "speed": w.speed, "dead": w.dead}
                        for w in self.workers],
            "steals": self.steals, "stalls": self.stalls, "wasted_bytes": self.wasted,
        }

    async def run(self) -> None:
        for w in self.workers:
            w.task = asyncio.create_task(self._run_worker(w))
        last = last_save = time.monotonic()
        try:
            while self.done_bytes < self.size:
                await asyncio.sleep(min(self.settings.interval, 0.1))
                if self.fatal:
                    raise self.fatal
                if all(w.task.done() for w in self.workers) and self.done_bytes < self.size:
                    for w in self.workers:               # surface programming errors
                        if not w.task.cancelled() and w.task.exception():
                            raise w.task.exception()
                    raise DownloadFailed(f"all workers gave up. Last error: {self.last_error}")
                now = time.monotonic()
                if now - last >= self.settings.interval:
                    self._sample(now - last)
                    last = now
                    self.on_progress(self.snapshot(),
                                     [(w.id, w.interface, w.speed) for w in self.workers if w.segment])
                if now - last_save >= self.settings.save_every:
                    await self.on_save(self.segments)
                    last_save = now
        finally:
            for w in self.workers:
                w.task.cancel()
            await asyncio.gather(*(w.task for w in self.workers), return_exceptions=True)
            await self.on_save(self.segments)
            self.on_progress(self.snapshot(), [])
