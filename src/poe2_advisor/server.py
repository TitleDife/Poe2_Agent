"""FastAPI app: dashboard files, AppState over HTTP and WebSocket, user actions."""
from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .paths import discover_builds

log = logging.getLogger(__name__)

HOST = "127.0.0.1"  # local only: the dashboard is never exposed to the network
WEB_DIR = Path(__file__).parent / "web"


class StateHub:
    """Fans published states out to WebSocket clients.

    `publish` is called from service threads while the service lock is held, so it
    only stores the latest state and schedules a broadcast on the event loop.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: dict[str, Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[asyncio.Event] = set()  # touched on the loop only

    def attach(self, loop: asyncio.AbstractEventLoop | None) -> None:
        with self._lock:
            self._loop = loop

    def latest(self) -> dict[str, Any] | None:
        with self._lock:
            return self._latest

    def publish(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._latest = state
            loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._wake_clients)
        except RuntimeError:  # loop already closed (shutdown)
            pass

    def _wake_clients(self) -> None:
        for event in self._clients:
            event.set()

    def subscribe(self) -> asyncio.Event:
        event = asyncio.Event()
        self._clients.add(event)
        return event

    def unsubscribe(self, event: asyncio.Event) -> None:
        self._clients.discard(event)


class LocalOnly:
    """ASGI guard against DNS rebinding and cross-site WebSockets: the Host header must
    be 127.0.0.1:<port> or localhost:<port>, and a WebSocket Origin, when sent, must be
    http://127.0.0.1:<port> or http://localhost:<port>."""

    def __init__(self, app: Any, port: int) -> None:
        self.app = app
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{h}" for h in self.hosts}

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        host_ok = headers.get("host", "").lower() in self.hosts
        if scope["type"] == "http":
            if not host_ok:
                await PlainTextResponse("forbidden host", status_code=403)(scope, receive, send)
                return
        else:
            origin = headers.get("origin")
            if not host_ok or (origin is not None and origin.lower() not in self.origins):
                await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


class MainSkillBody(BaseModel):
    index: int


class PresetBody(BaseModel):
    preset: str


class SourceBody(BaseModel):
    kind: str
    path: str | None = None


def _build_names(builds: Path | None) -> list[str]:
    if builds is None:
        return []
    return sorted(p.name for p in builds.glob("*.xml") if p.is_file())


def create_app(service: Any) -> FastAPI:
    """App for one AnalysisService. Installs its own publish callback on the service
    and starts/stops the service with the app's lifespan. Serve it on HOST only."""
    hub = StateHub()
    service.publish = hub.publish

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hub.attach(asyncio.get_running_loop())
        await asyncio.to_thread(service.start)
        try:
            yield
        finally:
            hub.attach(None)
            await asyncio.to_thread(service.stop)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LocalOnly, port=service.config.port)
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/state")
    def get_state() -> dict[str, Any]:
        return service.state()

    @app.get("/api/builds")
    def get_builds() -> dict[str, list[str]]:
        return {"builds": _build_names(discover_builds(service.config))}

    @app.post("/api/main-skill")
    def post_main_skill(body: MainSkillBody) -> dict[str, bool]:
        service.set_main_skill(body.index)
        return {"ok": True}

    @app.post("/api/preset")
    def post_preset(body: PresetBody) -> dict[str, bool]:
        try:
            service.set_preset(body.preset)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/source")
    def post_source(body: SourceBody) -> dict[str, bool]:
        if body.kind == "character":
            service.select_source("character", None)
        elif body.kind == "build":
            builds = discover_builds(service.config)
            # Only a name from the builds list: no paths outside the builds folder.
            if builds is None or body.path not in _build_names(builds):
                raise HTTPException(400, "unknown build")
            service.select_source("build", builds / body.path)
        else:
            raise HTTPException(400, "unknown source kind")
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        event = hub.subscribe()
        closed = False

        async def watch_close() -> None:
            # The dashboard never sends; this only notices the client leaving.
            nonlocal closed
            try:
                while True:
                    await socket.receive_text()
            except WebSocketDisconnect:
                pass
            finally:
                closed = True
                event.set()

        watcher = asyncio.create_task(watch_close())
        try:
            state = hub.latest() or await asyncio.to_thread(service.state)
            await socket.send_json(state)
            while True:
                await event.wait()
                event.clear()
                if closed:
                    break
                state = hub.latest()
                if state is not None:
                    await socket.send_json(state)
        except (WebSocketDisconnect, RuntimeError):
            pass  # client went away mid-send
        finally:
            hub.unsubscribe(event)
            watcher.cancel()

    return app
