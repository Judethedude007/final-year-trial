"""Segment Planner: non-overlapping byte ranges that cover the whole file (FR4)."""
from dataclasses import dataclass


@dataclass(eq=False)
class Segment:
    start: int
    end: int                 # inclusive; work stealing can lower it
    pos: int                 # next byte to write
    interface: str = ""
    worker: int = -1
    status: str = "pending"  # pending | active | done
    retries: int = 0
    id: int | None = None

    @property
    def remaining(self) -> int:
        return max(0, self.end - self.pos + 1)


def plan(size: int, workers: int, per_worker: int = 4, min_segment: int = 1 << 20) -> list[Segment]:
    if size <= 0:
        return []
    count = max(1, min(workers * per_worker, size // max(1, min_segment)))
    base, extra = divmod(size, count)
    segments, start = [], 0
    for i in range(count):
        length = base + (1 if i < extra else 0)
        segments.append(Segment(start, start + length - 1, start))
        start += length
    return segments
