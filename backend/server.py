"""Loopback-only Agora server. Real providers require an explicit --live launch."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import os
import resource
import secrets
import shutil
import sqlite3
import sys
import tempfile

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Query
from fastapi.responses import HTMLResponse, Response, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.core.chat import Chat, MODELS, official, demo
from backend.core.runtime import ProbeError
from backend.core.storage import ROOT, MB, tree_bytes, StorageLimit

UI = ROOT / "frontend"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    agent: str = Field(max_length=8)
    room: int | None = Field(default=None, gt=0, lt=2**63)
    prompt: str = Field(min_length=1, max_length=65536)


def make_app(path, port, live=False):
    host = f"127.0.0.1:{port}"
    origin = "http://" + host
    token = secrets.token_hex(32)

    @asynccontextmanager
    async def lifespan(app):
        app.state.chat = Chat(path, official if live else demo)
        try:
            yield
        finally:
            await app.state.chat.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def secure(req: Request, call_next):
        h = req.headers
        if h.get("host") != host or h.get("origin", origin) != origin:
            return Response(status_code=403)
        if req.url.path.startswith("/api/") and h.get("x-agora") != token:
            return Response(status_code=403)
        if req.method == "POST":
            if h.get("origin") != origin or h.get("content-type") != "application/json":
                return Response(status_code=403)
            length = h.get("content-length", "")
            if not length.isdecimal() or len(length)>6 or int(length)>150000 or "transfer-encoding" in h:
                return Response(status_code=413)
        response = await call_next(req)
        response.headers.update({
            "Cache-Control":"no-store", "X-Content-Type-Options":"nosniff", "Referrer-Policy":"no-referrer",
            "Content-Security-Policy":f"default-src 'self'; connect-src 'self' ws://{host}; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'"
        })
        return response

    @app.exception_handler(ProbeError)
    @app.exception_handler(StorageLimit)
    @app.exception_handler(sqlite3.Error)
    async def failure(request, exc):
        return JSONResponse({"error":str(exc) if isinstance(exc,ProbeError) else "STORAGE_LIMIT"},status_code=409)

    @app.get("/")
    async def page():
        return HTMLResponse((UI/"index.html").read_text().replace("AGORA_TOKEN",token))

    @app.get("/app.js")
    async def js():
        return Response((UI/"app.js").read_bytes(),media_type="text/javascript")

    @app.get("/app.css")
    async def css():
        return Response((UI/"app.css").read_bytes(),media_type="text/css")

    @app.get("/api/state")
    async def state(q: str=Query("",max_length=100), before: int=Query(0,ge=0,lt=2**63)):
        c = app.state.chat
        rooms = c.rooms(q,before)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return dict(live=live,models=MODELS,rooms=rooms[:50],older=len(rooms)>50,paused=c.paused(),
                    busy={a:r for a,(r,_) in c.jobs.items()},size=round(tree_bytes(path)/MB,2),
                    free=round(shutil.disk_usage(path).free/1024**3,1),
                    peak=round(rss*(1 if sys.platform=="darwin" else 1024)/MB,1))

    @app.get("/api/history/{room}")
    async def history(room: int, before: int=Query(0,ge=0,lt=2**63)):
        if not 0<room<2**63:
            raise ProbeError("BAD_INPUT")
        return app.state.chat.history(room,before)

    @app.post("/api/send")
    async def send(body: Input):
        return {"room":app.state.chat.send(body.agent, body.room, body.prompt.strip())}

    @app.post("/api/stop")
    async def stop(room: int | None=None):
        await app.state.chat.stop(room)
        return {"ok":True}

    @app.post("/api/reset")
    async def reset(agent: str):
        c = app.state.chat
        with c.db:
            c.db.execute("DELETE FROM paused WHERE agent=?", (agent,))
        c.notify()
        return {"ok":True}

    @app.websocket("/events")
    async def events(ws: WebSocket):
        if ws.headers.get("host")!=host or ws.headers.get("origin")!=origin:
            await ws.close(code=1008)
            return
        await ws.accept()
        c = app.state.chat
        signal = asyncio.Event()
        try:
            if await asyncio.wait_for(ws.receive_text(), 4)!=token:
                await ws.close(code=1008)
                return
            c.listeners.add(signal)
            signal.set()
            async def publish():
                while True:
                    await signal.wait()
                    signal.clear()
                    await ws.send_text("refresh")

            # Listen for a disconnect even while there are no active turns.
            publisher = asyncio.create_task(publish())
            try:
                packet = await ws.receive()
                if packet["type"] != "websocket.disconnect":
                    await ws.close(code=1008)
            finally:
                publisher.cancel()
                await asyncio.gather(publisher, return_exceptions=True)
        except (WebSocketDisconnect, TimeoutError, OSError):
            pass
        finally:
            c.listeners.discard(signal)

    return app


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",help="使用本机已登录的 GPT 和 Claude 订阅，发送消息消耗额度")
    parser.add_argument("--port",default=8000,type=int)
    args=parser.parse_args()
    os.umask(0o077)
    temp=None if args.live else tempfile.TemporaryDirectory(prefix="agora-demo-")
    try:
        path=ROOT/"data" if args.live else Path(temp.name)
        print("Agora ·", "订阅模式" if args.live else "离线演示", f"http://127.0.0.1:{args.port}",flush=True)
        uvicorn.run(make_app(path,args.port,args.live),host="127.0.0.1",port=args.port,
                    proxy_headers=False, access_log=False, ws="websockets-sansio",ws_max_size=1024)
    finally:
        if temp:
            temp.cleanup()
