"""Local single-process HTTP interface. Identity comes from an HttpOnly browser cookie."""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager, suppress
from datetime import date
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .actions import TodoArgs, change_todo
from .config import Settings, now
from .memory import LocalEncoder, Memory, terms
from .model import ChatModel
from .runtime import TERMINAL, Runtime
from .store import Store, pack, uid
from .tools import Registry

COOKIE = "mini_agent_owner"


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class Conversation(Input):
    title: str = Field(default="新对话", min_length=1, max_length=80)


class Ask(Input):
    question: str = Field(min_length=1, max_length=4000)
    request_id: str = Field(
        default_factory=uid, min_length=8, max_length=80, pattern="^[a-zA-Z0-9_-]+$"
    )


class Recall(Input):
    query: str = Field(default="", max_length=350)
    start: date | None = None
    end: date | None = None


def create_app(cfg: Settings | None = None, *, model=None, encoder=None, transport=None):
    cfg = cfg or Settings.load()

    @asynccontextmanager
    async def lifespan(app):
        nonlocal store, mem, tools, runtime
        store = Store(cfg.data)
        enc = encoder or LocalEncoder(cfg.models)
        await asyncio.to_thread(terms, "初始化分词")
        async with httpx.AsyncClient(
            transport=transport, timeout=12, follow_redirects=False
        ) as http:
            mem = Memory(store, enc)
            tools = Registry(cfg, store, mem, http)
            runtime = Runtime(cfg, store, model or ChatModel(cfg, http), tools, mem)
            app.state.runtime = runtime
            rebuild = asyncio.create_task(mem.rebuild())
            try:
                yield
            finally:
                rebuild.cancel()
                with suppress(asyncio.CancelledError):
                    await rebuild
                await runtime.shutdown()
                store.db.close()

    store = mem = tools = runtime = None
    app = FastAPI(
        title="Mini Agent", version="1.0", lifespan=lifespan, docs_url=None, redoc_url=None
    )
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    @app.middleware("http")
    async def guard(request: Request, handler):
        origin = request.headers.get("origin")
        if (
            request.method not in {"GET", "HEAD"}
            and origin
            and urlsplit(origin).netloc != request.headers.get("host")
        ):
            return JSONResponse({"detail": "不接受跨站请求"}, status_code=403)
        token = request.cookies.get(COOKIE, "")
        fresh = not re.fullmatch(r"[0-9a-f]{32}", token)
        request.state.owner = uid() if fresh else token
        response = await handler(request)
        if fresh and request.url.path.startswith("/api/") and request.url.path != "/api/health":
            response.set_cookie(
                COOKIE, request.state.owner, httponly=True, samesite="strict", max_age=31_536_000
            )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(ValueError)
    async def value_error(request, exc):
        return JSONResponse({"detail": str(exc)[:240]}, status_code=422)

    def authorize(request, sid):
        if not store.one("SELECT 1 FROM sessions WHERE id=? AND owner=?", sid, request.state.owner):
            raise HTTPException(404, "会话不存在或不属于当前浏览器")

    def run_for(request, rid):
        row = store.one(
            """SELECT r.sid,r.status FROM runs r JOIN sessions s ON s.id=r.sid
                      WHERE r.id=? AND s.owner=?""",
            rid,
            request.state.owner,
        )
        if not row:
            raise HTTPException(404, "未找到运行记录")
        return row

    def idle(sid):
        if runtime.busy(sid):
            raise HTTPException(409, "该会话仍在运行，请等任务结束或先停止")

    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "model": cfg.model,
            "configured": bool(cfg.key or model),
            "retrieval": "hybrid" if mem.encoder.ready else "bm25",
            "reason": getattr(mem.encoder, "failure", ""),
            "budget": cfg.context_budget,
            "keep_turns": cfg.keep_turns,
            "max_steps": cfg.max_steps,
        }

    @app.get("/api/sessions")
    async def sessions(request: Request):
        return store.sessions(request.state.owner)

    @app.post("/api/sessions", status_code=201)
    async def create(request: Request, data: Conversation):
        return store.create(request.state.owner, data.title)

    @app.get("/api/sessions/{sid}")
    async def session(
        request: Request, sid: str, before: int | None = Query(default=None, ge=1, le=2**63 - 1)
    ):
        authorize(request, sid)
        rows = store.history(sid, before, limit=31)
        return {
            "session": store.session(sid),
            "runs": rows[-30:],
            "more": len(rows) > 30,
            "todos": store.todos(sid),
            "facts": mem.facts(sid, limit=40),
            "memory_count": store.one(
                "SELECT count(*) AS n FROM memories WHERE sid=? AND active=1", sid
            )["n"],
        }

    @app.patch("/api/sessions/{sid}")
    async def rename(request: Request, sid: str, data: Conversation):
        authorize(request, sid)
        with store.db:
            store.db.execute(
                "UPDATE sessions SET title=?,updated=? WHERE id=?", (data.title, now(), sid)
            )
        return store.session(sid)

    @app.delete("/api/sessions/{sid}")
    async def remove(request: Request, sid: str):
        authorize(request, sid)
        idle(sid)
        with store.db:
            store.db.execute("DELETE FROM sessions WHERE id=?", (sid,))
        return {"ok": True}

    @app.post("/api/sessions/{sid}/todos")
    async def todos(request: Request, sid: str, data: TodoArgs):
        authorize(request, sid)
        if data.action != "list":
            idle(sid)
        return change_todo(store, sid, data)

    @app.post("/api/sessions/{sid}/recall")
    async def recall(request: Request, sid: str, data: Recall):
        authorize(request, sid)
        if not data.query and not (data.start or data.end):
            raise HTTPException(422, "请输入关键词或日期")
        return await mem.search(
            sid,
            data.query,
            data.start and data.start.isoformat(),
            data.end and data.end.isoformat(),
        )

    @app.get("/api/sessions/{sid}/artifacts/{ident}")
    async def full_text(request: Request, sid: str, ident: str):
        authorize(request, sid)
        data = store.read_artifact(sid, ident)
        if not data:
            raise HTTPException(404, "当前会话没有该结果")
        return data

    @app.post("/api/sessions/{sid}/runs", status_code=202)
    async def submit(request: Request, sid: str, data: Ask):
        authorize(request, sid)
        if store.one("SELECT count(*) AS n FROM runs WHERE sid=? AND status='queued'", sid)[
            "n"
        ] >= 10 and not store.one(
            "SELECT 1 FROM runs WHERE sid=? AND request_id=?", sid, data.request_id
        ):
            raise HTTPException(429, "该会话排队消息过多，请稍后再试")
        return runtime.submit(sid, data.question, data.request_id)

    @app.post("/api/runs/{rid}/cancel")
    async def cancel(request: Request, rid: str):
        row = run_for(request, rid)
        return {"requested": runtime.cancel(rid) if row["status"] not in TERMINAL else False}

    @app.get("/api/runs/{rid}/events")
    async def events(request: Request, rid: str, after: int = Query(default=0, ge=0, le=2**63 - 1)):
        run_for(request, rid)
        header = request.headers.get("last-event-id", "")
        if header.isdigit() and len(header) < 19:
            after = max(after, int(header))

        async def stream():
            cursor = after
            ticks = 0
            while True:
                rows = store.events(rid, cursor)
                for row in rows:
                    cursor = row["seq"]
                    yield f"id: {cursor}\ndata: {pack(row)}\n\n"
                    if row["kind"] == "end":
                        return
                if not rows:
                    status = store.one("SELECT status FROM runs WHERE id=?", rid)
                    if not status or status["status"] in TERMINAL:
                        return
                ticks += 1
                if ticks % 120 == 0:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.08)

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    if cfg.web.is_dir():
        app.mount("/", StaticFiles(directory=cfg.web, html=True), name="web")
    return app


app = create_app()
