"""One download from start to finish (flowchart, figure 5.2)."""
import asyncio
import os
import time
from dataclasses import asdict
from pathlib import Path

from . import verifier
from .interfaces import DEFAULT, check_names, make_client
from .planner import plan
from .probe import probe
from .scheduler import DownloadFailed, FileChanged, Scheduler, Settings
from .store import Store


class Download:
    def __init__(self, store: Store, download_id: int, settings: Settings | None = None,
                 listener=None):
        self.store, self.id = store, download_id
        self.settings = settings or Settings()
        self.listener = listener or (lambda event: None)
        self.last_event: dict = {}

    def _emit(self, status: str, **extra) -> None:
        self.last_event = {**self.last_event, "id": self.id, "status": status, **extra}
        self.listener(self.last_event)

    async def run(self) -> dict:
        row = self.store.get(self.id)
        begun, elapsed = time.monotonic(), row["elapsed"] or 0
        self.store.update(self.id, status="running", error=None)
        self._emit("running")
        status, error = "completed", None
        try:
            await self._download(row)
        except asyncio.CancelledError:
            status = "paused"
            raise
        except Exception as exc:
            status, error = "failed", str(exc) or repr(exc)
        finally:
            total = elapsed + time.monotonic() - begun
            self.store.update(self.id, status=status, error=error, elapsed=total)
            self._emit(status, error=error, elapsed=total)
        return self.store.get(self.id)

    async def _download(self, row: dict) -> None:
        names = row["interfaces"].split(",")
        check_names(names)
        url, output = row["url"], Path(row["output"])
        part = output.with_name(output.name + ".part")
        output.parent.mkdir(parents=True, exist_ok=True)

        info, errors = None, []
        for name in names:                      # one interface may be down
            try:
                async with make_client(name) as client:
                    info = await probe(client, url)
                break
            except Exception as exc:
                errors.append(f"{name}: {exc!r}")
        if info is None:
            raise DownloadFailed("cannot reach the server. " + "; ".join(errors))

        if not info.ranges or info.size is None:
            await self._single(names[0], url, part, info.size)   # FR9 fallback
        else:
            await self._parallel(row, names, url, part, info)

        expected = row["expected_sha256"]
        if expected:
            self._emit("verifying")
            actual = await asyncio.to_thread(verifier.sha256_file, part)
            if actual != expected.lower() and info.ranges:
                async with make_client(names[0]) as client:
                    fixed = await verifier.repair(client, url, info.validator, part, info.size)
                self._emit("verifying", repaired_blocks=fixed)
                actual = await asyncio.to_thread(verifier.sha256_file, part)
            if actual != expected.lower():
                self.store.clear_segments(self.id)
                raise DownloadFailed(f"checksum mismatch: got {actual}")
        os.replace(part, output)

    async def _parallel(self, row, names, url, part, info) -> None:
        saved = self.store.segments(self.id)
        unchanged = (saved and part.exists() and part.stat().st_size == info.size
                     and row["total_size"] == info.size and row["etag"] == info.validator)
        if unchanged:
            segments = saved                                      # resume
        else:
            self.store.clear_segments(self.id)
            segments = plan(info.size, len(names) * self.settings.workers_per_interface,
                            self.settings.segments_per_worker, self.settings.min_segment)
            with open(part, "wb") as f:
                f.truncate(info.size)                             # pre-allocate (sparse)
        self.store.update(self.id, total_size=info.size, etag=info.validator)

        fd = os.open(part, os.O_WRONLY)

        async def save(segs):
            # Snapshot first, then flush the data, then record it: the database
            # never claims bytes that are not on disk, even after a power cut.
            rows = [(s, (s.start, s.end, s.pos, s.worker, s.interface,
                         "done" if s.pos > s.end else s.status, s.retries)) for s in segs]
            await asyncio.to_thread(os.fdatasync, fd)
            self.store.save_segments(self.id, rows)

        def progress(snapshot, samples):
            self.store.add_samples(self.id, samples)
            self._emit("running", **snapshot)

        scheduler = Scheduler(url, info.validator, info.size, fd, segments, names,
                              self.settings, save, progress)
        try:
            await save(segments)
            await scheduler.run()
        except FileChanged:
            self.store.clear_segments(self.id)
            raise DownloadFailed("the file changed on the server during the download; "
                                 "resume to start it again from the beginning")
        finally:
            self.store.update(self.id, wasted_bytes=(row["wasted_bytes"] or 0) + scheduler.wasted)
            os.close(fd)

    async def _single(self, name, url, part, size) -> None:
        done, window, last = 0, 0, time.monotonic()
        async with make_client(name) as client:
            async with client.stream("GET", url) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    async for chunk in r.aiter_raw():
                        f.write(chunk)
                        done += len(chunk)
                        window += len(chunk)
                        now = time.monotonic()
                        if now - last >= self.settings.interval:
                            speed = window / (now - last)
                            self._emit("running", bytes_done=done, total_size=size, speed=speed,
                                       interfaces={name: {"speed": speed, "bytes": done}})
                            window, last = 0, now
        if size is not None and done != size:
            raise DownloadFailed(f"incomplete: {done} of {size} bytes")
        self._emit("running", bytes_done=done, total_size=done, speed=0,
                   interfaces={name: {"speed": 0, "bytes": done}})
