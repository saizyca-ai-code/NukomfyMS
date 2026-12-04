"""管理 API（docs/DESIGN.md §7.5、§8.4，`/api/v1/admin`，header `X-NMS-Admin-Password`）。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from . import launch as launch_mod
from . import scheduling as sch
from .api_worker import effective_launch
from .context import Context, get_ctx
from .models import Job, LaunchConfig, Pool, Task, Worker, WorkerPool
from .security import verify_password
from .serialize import job_dict, worker_dict


def require_admin(
    request: Request,
    x_nms_admin_password: str = Header(""),
    ctx: Context = Depends(get_ctx),
) -> None:
    if not ctx.settings.admin_password_hash:
        raise HTTPException(503, "Dispatcher 尚未設定管理密碼")
    ip = request.client.host if request.client else "?"
    if ctx.admin_limiter.blocked(ip):
        raise HTTPException(429, "密碼錯誤次數過多，請稍後再試")
    if not verify_password(x_nms_admin_password, ctx.settings.admin_password_hash):
        ctx.admin_limiter.fail(ip)
        raise HTTPException(401, "管理密碼錯誤")
    ctx.admin_limiter.success(ip)


router = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/check")
def check():
    """Nuke 驗證管理密碼用。"""
    return {"ok": True}


def _get_worker(s, worker_id: str) -> Worker:
    w = s.get(Worker, worker_id)
    if w is None:
        raise HTTPException(404, "沒有這台 Worker")
    return w


class ModeIn(BaseModel):
    mode: Literal["active", "draining", "disabled"]


@router.post("/workers/{worker_id}/mode")
def set_mode(worker_id: str, body: ModeIn, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        w = _get_worker(s, worker_id)
        w.mode = body.mode
        return worker_dict(w)


class ComfyActionIn(BaseModel):
    action: Literal["start", "stop", "restart", "free"]
    force: bool = False


@router.post("/workers/{worker_id}/comfyui")
def comfyui_action(worker_id: str, body: ComfyActionIn, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        w = _get_worker(s, worker_id)
        if body.action != "free" and w.comfyui_mode != "managed":
            raise HTTPException(409, "attach 模式的 ComfyUI 不是 Worker 啟動的，只能 free")
        if body.action == "start":
            w.comfyui_desired = "running"
        elif body.action == "stop":
            w.comfyui_desired = "stopped"
        cmd = {"start": None, "stop": "stop_comfyui", "restart": "restart_comfyui", "free": "free_memory"}[body.action]
        if cmd:
            w.pending_commands = [*(w.pending_commands or []), {"type": cmd, "force": body.force}]
        return worker_dict(w)


@router.delete("/workers/{worker_id}")
def delete_worker(worker_id: str, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        w = _get_worker(s, worker_id)
        if w.status == "online":
            raise HTTPException(409, "只能移除已離線的 Worker")
        if sch.held_task(s, w.id) is not None:
            raise HTTPException(409, "這台還持有 task，等 lease 過期後再移除")
        s.delete(w)
        s.execute(LaunchConfig.__table__.delete().where(LaunchConfig.scope == worker_id))
        return {"ok": True}


class WorkerPoolsIn(BaseModel):
    pool_ids: list[str]


@router.put("/workers/{worker_id}/pools")
def set_worker_pools(worker_id: str, body: WorkerPoolsIn, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        _get_worker(s, worker_id)
        known = set(s.scalars(select(Pool.id)))
        if any(p not in known for p in body.pool_ids):
            raise HTTPException(422, "有不存在的 pool")
        s.execute(WorkerPool.__table__.delete().where(WorkerPool.worker_id == worker_id))
        for pos, pid in enumerate(dict.fromkeys(body.pool_ids)):
            s.add(WorkerPool(worker_id=worker_id, pool_id=pid, position=pos))
        return {"pool_ids": list(dict.fromkeys(body.pool_ids))}


class PoolIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""


@router.post("/pools", status_code=201)
def create_pool(body: PoolIn, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        if s.scalars(select(Pool).where(Pool.name == body.name)).first():
            raise HTTPException(409, "名稱重複")
        p = Pool(name=body.name, description=body.description)
        s.add(p)
        s.flush()
        return {"id": p.id, "name": p.name, "description": p.description}


@router.patch("/pools/{pool_id}")
def update_pool(pool_id: str, body: PoolIn, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        p = s.get(Pool, pool_id)
        if p is None:
            raise HTTPException(404, "沒有這個 pool")
        p.name, p.description = body.name, body.description
        return {"id": p.id, "name": p.name, "description": p.description}


@router.delete("/pools/{pool_id}")
def delete_pool(pool_id: str, ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        p = s.get(Pool, pool_id)
        if p is None:
            raise HTTPException(404, "沒有這個 pool")
        # 從排隊中的 task 拿掉這個 pool
        for t in s.scalars(select(Task).where(Task.status.in_(("queued", "suspended")))):
            if pool_id in (t.pool_ids or []):
                t.pool_ids = [x for x in t.pool_ids if x != pool_id]
                t.updated_at = now
        s.execute(WorkerPool.__table__.delete().where(WorkerPool.pool_id == pool_id))
        s.delete(p)
        return {"ok": True}


class PriorityIn(BaseModel):
    priority: int = Field(ge=0, le=100)


@router.post("/jobs/{job_id}/priority")
def set_priority(job_id: str, body: PriorityIn, ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        job = s.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "沒有這個 job")
        job.priority = body.priority
        job.updated_at = now
        s.execute(update(Task).where(Task.job_id == job_id).values(priority=body.priority, updated_at=now))
        return job_dict(job)


# ---------------------------------------------------------------- 啟動參數（§8.4）


class LaunchIn(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)
    env: dict[str, Any] = Field(default_factory=dict)


def _get_launch(s, scope: str) -> dict:
    c = s.get(LaunchConfig, scope)
    return {"args": c.args if c else {}, "env": c.env if c else {}}


def _put_launch(s, scope: str, body: LaunchIn, now) -> None:
    try:
        launch_mod.validate(body.args, body.env)
    except launch_mod.LaunchConfigError as e:
        raise HTTPException(422, str(e))
    c = s.get(LaunchConfig, scope)
    if c is None:
        s.add(LaunchConfig(scope=scope, args=body.args, env=body.env, updated_at=now))
    else:
        c.args, c.env, c.updated_at = body.args, body.env, now


@router.get("/launch_config/default")
def get_default_launch(ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        return _get_launch(s, "default")


@router.put("/launch_config/default")
def put_default_launch(body: LaunchIn, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        _put_launch(s, "default", body, ctx.now())
        s.execute(update(Worker).values(launch_version=Worker.launch_version + 1))
        return _get_launch(s, "default")


@router.get("/workers/{worker_id}/launch_config")
def get_worker_launch(worker_id: str, ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        _get_worker(s, worker_id)
        return _get_launch(s, worker_id)


@router.put("/workers/{worker_id}/launch_config")
def put_worker_launch(worker_id: str, body: LaunchIn, ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        w = _get_worker(s, worker_id)
        _put_launch(s, worker_id, body, ctx.now())
        w.launch_version += 1
        return _get_launch(s, worker_id)


@router.get("/workers/{worker_id}/launch_config/effective")
def get_effective_launch(worker_id: str, ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        w = _get_worker(s, worker_id)
        return {"version": w.launch_version, "applied_version": w.launch_applied_version,
                "launch_error": w.launch_error, **effective_launch(s, worker_id)}


class ApplyIn(BaseModel):
    now: bool = False


@router.post("/workers/{worker_id}/launch_config/apply")
def apply_launch(worker_id: str, body: ApplyIn, ctx: Context = Depends(get_ctx)):
    """平常 Worker 在空檔自動套用；`now: true` 立刻套用，執行中的 task 以 preempted 重排。"""
    with ctx.db.write() as s:
        w = _get_worker(s, worker_id)
        if w.comfyui_mode != "managed":
            raise HTTPException(409, "attach 模式不套用啟動參數")
        w.pending_commands = [*(w.pending_commands or []), {"type": "apply_launch_config", "now": body.now}]
        return worker_dict(w)
