"""FastAPI 應用程式與背景收回程序。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import __version__
from . import scheduling as sch
from .api_admin import router as admin_router
from .api_nuke import router as nuke_router
from .api_worker import router as worker_router
from .config import Settings
from .context import Context
from .db import Database

log = logging.getLogger("nms.dispatcher")


def reap_once(ctx: Context) -> dict[str, int]:
    with ctx.db.write() as s:
        return sch.reap(s, ctx.settings, ctx.now())


async def _reaper(ctx: Context) -> None:
    while True:
        await asyncio.sleep(ctx.settings.reaper_interval_sec)
        try:
            result = await asyncio.to_thread(reap_once, ctx)
            if any(result.values()):
                log.info("收回過期 lease %(expired)s 個、離線 Worker %(offline)s 台", result)
        except Exception:
            log.exception("背景收回失敗")


def create_app(settings: Settings | None = None, ctx: Context | None = None, run_reaper: bool = True) -> FastAPI:
    if ctx is None:
        settings = settings or Settings.load()
        db = Database(settings.database_url)
        db.create_all()
        ctx = Context(settings=settings, db=db)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not ctx.settings.worker_token_hash:
            log.warning("尚未設定 worker_token_hash，Worker 無法連線（nms-dispatcher new-worker-token）")
        task = asyncio.create_task(_reaper(ctx)) if run_reaper else None
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="NukomfyMS Dispatcher", version=__version__, lifespan=lifespan)
    app.state.ctx = ctx
    app.include_router(nuke_router)
    app.include_router(worker_router)
    app.include_router(admin_router)

    @app.get("/api/v1/ping")
    def ping():
        return {"ok": True, "service": "nukomfyms-dispatcher", "version": __version__}

    return app
