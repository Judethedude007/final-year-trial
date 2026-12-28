"""REST API and WebSocket progress stream (section 5.9, FR1, FR10)."""
import asyncio
import os
import re
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .cli import filename_from
from .engine import Download
from .interfaces import DEFAULT, check_names, list_interfaces
from .store import Store

# Only pages served from this computer may call the API.
LOCAL_ORIGIN = r"https?://(localhost|127\.0\.0\.1)(:\d+)?"
HOSTS = ["localhost", "127.0.0.1", "testserver"]
if name := os.environ.get("CODESPACE_NAME"):   # this codespace's own forwarded address
    domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    LOCAL_ORIGIN = rf"({LOCAL_ORIGIN}|https://{re.escape(name)}-\d+\.{re.escape(domain)})"
    HOSTS.append(f"*.{domain}")


class NewDownload(BaseModel):
    url: str = Field(pattern=r"^https?://")
    filename: str | None = None
    interfaces: list[str] = [DEFAULT]
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")


def create_app(db_path, download_dir) -> FastAPI:
    store = Store(db_path)
    folder = Path(download_dir).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    tasks: dict[int, asyncio.Task] = {}
    live: dict[int, dict] = {}

    # A crash leaves "running" rows behind; they can be resumed.
    for d in store.history():
        if d["status"] in ("running", "queued"):
            store.update(d["id"], status="paused")

    def start(download_id: int) -> None:
        job = Download(store, download_id, listener=lambda e: live.__setitem__(download_id, e))
        tasks[download_id] = asyncio.create_task(job.run())

    async def stop(download_id: int) -> bool:
        task = tasks.pop(download_id, None)
        if not task or task.done():
            return False
        task.cancel()
        await asyncio.wait([task])
        return True

    @asynccontextmanager
    async def lifespan(app):
        yield
        for download_id in list(tasks):
            await stop(download_id)

    app = FastAPI(title="MIDPD", lifespan=lifespan)
    @app.middleware("http")
    async def refuse_other_sites(request, call_next):
        """A web page on another site must not be able to start or delete downloads."""
        origin = request.headers.get("origin")
        if origin and not re.fullmatch(LOCAL_ORIGIN, origin):
            return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)

    app.add_middleware(CORSMiddleware, allow_origin_regex=LOCAL_ORIGIN,
                       allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)

    def find(download_id: int) -> dict:
        row = store.get(download_id)
        if not row:
            raise HTTPException(404, "no such download")
        return row

    @app.get("/")
    async def page():
        return FileResponse(Path(__file__).with_name("web.html"))

    @app.get("/interfaces")
    async def interfaces():
        found = list_interfaces()
        store.save_interfaces(found)
        return [asdict(i) for i in found]

    @app.post("/downloads", status_code=201)
    async def create(body: NewDownload):
        try:
            check_names(body.interfaces)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        if not body.interfaces:
            raise HTTPException(422, "choose at least one interface")
        name = body.filename or filename_from(body.url)
        if name != Path(name).name or name in (".", "..") or not name:
            raise HTTPException(422, "filename must be a plain file name")
        output = folder / name
        stem, suffix, n = output.stem, output.suffix, 1
        taken = {d["output"] for d in store.history()}
        while output.exists() or str(output) in taken:    # never overwrite
            output, n = folder / f"{stem}-{n}{suffix}", n + 1
        download_id = store.create(body.url, output, body.interfaces, body.sha256)
        start(download_id)
        return find(download_id)

    @app.get("/downloads")
    async def history():
        return store.history()

    @app.get("/downloads/{download_id}")
    async def details(download_id: int):
        return {**find(download_id), "segments": [asdict(s) for s in store.segments(download_id)],
                "live": live.get(download_id)}

    @app.post("/downloads/{download_id}/pause")
    async def pause(download_id: int):
        find(download_id)
        if not await stop(download_id):
            raise HTTPException(409, "download is not running")
        return find(download_id)

    @app.post("/downloads/{download_id}/resume")
    async def resume(download_id: int):
        row = find(download_id)
        task = tasks.get(download_id)
        if (task and not task.done()) or row["status"] == "completed":
            raise HTTPException(409, "download is already running or finished")
        start(download_id)
        return find(download_id)

    @app.delete("/downloads/{download_id}", status_code=204)
    async def cancel(download_id: int):
        row = find(download_id)
        await stop(download_id)
        Path(row["output"] + ".part").unlink(missing_ok=True)  # finished files are kept
        store.delete(download_id)
        live.pop(download_id, None)

    @app.websocket("/ws/downloads/{download_id}")
    async def progress(ws: WebSocket, download_id: int):
        origin = ws.headers.get("origin")
        if (origin and not re.fullmatch(LOCAL_ORIGIN, origin)) or not store.get(download_id):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            while True:
                row = store.get(download_id)
                if not row:
                    break
                event = live.get(download_id) or {
                    "id": download_id, "status": row["status"], "total_size": row["total_size"],
                    "bytes_done": row["total_size"] if row["status"] == "completed" else 0}
                await ws.send_json({**event, "status": row["status"], "error": row["error"]})
                if row["status"] in ("completed", "failed", "paused"):
                    break
                await asyncio.sleep(0.5)
            await ws.close()
        except WebSocketDisconnect:
            pass

    return app
