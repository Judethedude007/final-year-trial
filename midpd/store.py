"""Progress Store: the four SQLite tables of section 5.8 (FR7)."""
import sqlite3
import time
from pathlib import Path

from .planner import Segment

SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads(
  id INTEGER PRIMARY KEY, url TEXT NOT NULL, output TEXT NOT NULL, interfaces TEXT NOT NULL,
  total_size INTEGER, etag TEXT, expected_sha256 TEXT, status TEXT NOT NULL,
  error TEXT, created_at REAL, elapsed REAL DEFAULT 0, wasted_bytes INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS segments(
  id INTEGER PRIMARY KEY, download_id INTEGER NOT NULL REFERENCES downloads(id) ON DELETE CASCADE,
  start_byte INTEGER, end_byte INTEGER, current_offset INTEGER, worker_id INTEGER,
  interface_id TEXT, status TEXT, retries INTEGER);
CREATE TABLE IF NOT EXISTS interfaces(name TEXT PRIMARY KEY, type TEXT, source_ip TEXT);
CREATE TABLE IF NOT EXISTS throughput_samples(
  download_id INTEGER NOT NULL REFERENCES downloads(id) ON DELETE CASCADE,
  worker_id INTEGER, interface TEXT, speed_bps REAL, sampled_at REAL);
"""


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def create(self, url, output, interfaces: list[str], sha256=None) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO downloads(url,output,interfaces,expected_sha256,status,created_at) "
                "VALUES(?,?,?,?,'queued',?)",
                (url, str(output), ",".join(interfaces), sha256, time.time())).lastrowid

    def update(self, download_id: int, **fields) -> None:
        cols = ",".join(f"{k}=?" for k in fields)  # keys come from our code only
        with self.db:
            self.db.execute(f"UPDATE downloads SET {cols} WHERE id=?", (*fields.values(), download_id))

    def get(self, download_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM downloads WHERE id=?", (download_id,)).fetchone()
        return dict(row) if row else None

    def history(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM downloads ORDER BY id DESC")]

    def delete(self, download_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM downloads WHERE id=?", (download_id,))

    def save_segments(self, download_id: int, rows: list[tuple[Segment, tuple]]) -> None:
        """`rows` pairs each segment with a snapshot (start,end,pos,worker,iface,status,retries)."""
        with self.db:
            for seg, snap in rows:
                if seg.id is None:
                    seg.id = self.db.execute(
                        "INSERT INTO segments(download_id,start_byte,end_byte,current_offset,"
                        "worker_id,interface_id,status,retries) VALUES(?,?,?,?,?,?,?,?)",
                        (download_id, *snap)).lastrowid
                else:
                    self.db.execute(
                        "UPDATE segments SET start_byte=?,end_byte=?,current_offset=?,worker_id=?,"
                        "interface_id=?,status=?,retries=? WHERE id=?", (*snap, seg.id))

    def segments(self, download_id: int) -> list[Segment]:
        rows = self.db.execute("SELECT * FROM segments WHERE download_id=? ORDER BY start_byte",
                               (download_id,))
        return [Segment(r["start_byte"], r["end_byte"], r["current_offset"], r["interface_id"] or "",
                        -1, "done" if r["status"] == "done" else "pending", 0, r["id"]) for r in rows]

    def clear_segments(self, download_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM segments WHERE download_id=?", (download_id,))

    def save_interfaces(self, interfaces) -> None:
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO interfaces VALUES(?,?,?)",
                                [(i.name, i.type, i.source_ip) for i in interfaces])

    def add_samples(self, download_id: int, samples: list[tuple[int, str, float]]) -> None:
        now = time.time()
        with self.db:
            self.db.executemany("INSERT INTO throughput_samples VALUES(?,?,?,?,?)",
                                [(download_id, w, i, s, now) for w, i, s in samples])

    def samples(self, download_id: int) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM throughput_samples WHERE download_id=? ORDER BY sampled_at", (download_id,))]
