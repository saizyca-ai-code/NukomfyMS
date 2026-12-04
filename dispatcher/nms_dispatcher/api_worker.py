"""Worker API（docs/DESIGN.md §8.2，`/worker/v1`，`Authorization: Bearer <worker token>`）。

Worker 以名稱識別（N10：token 是共用的）。註冊後拿到 worker_id，之後的請求都帶 `X-NMS-Worker-Id`。
"""

from __future__ import annotations

import gzip
import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import launch as launch_mod
from . import scheduling as sch
from .context import Context, get_ctx
from .models import ACTIVE_STATES, Job, LaunchConfig, ObjectInfoBlob, Task, Worker
from .security import check_token

router = APIRouter(prefix="/worker/v1", tags=["worker"])


def require_worker_token(authorization: str = Header(""), ctx: Context = Depends(get_ctx)) -> None:
    token = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    if not check_token(token, ctx.settings.worker_token_hash):
        raise HTTPException(401, "worker token 錯誤")


def current_worker(
    x_nms_worker_id: str = Header(""),
    _: None = Depends(require_worker_token),
    ctx: Context = Depends(get_ctx),
) -> str:
    if not x_nms_worker_id:
        raise HTTPException(400, "缺少 X-NMS-Worker-Id")
    return x_nms_worker_id


def _load_worker(s, worker_id: str) -> Worker:
    w = s.get(Worker, worker_id)
    if w is None:
        # Dispatcher 刪掉了這台（或資料庫重建）：Worker 收到 410 要重新註冊
        raise HTTPException(410, "請重新註冊")
    return w


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    os: str = ""
    agent_version: str = ""
    comfyui_version: str = ""
    comfyui_mode: str = "managed"
    comfyui_state: str = "stopped"
    comfyui_url: str = ""
    gpus: list[dict[str, Any]] = Field(default_factory=list)
    node_types: list[str] = Field(default_factory=list)
    object_info_hash: str = ""


@router.post("/register", dependencies=[Depends(require_worker_token)])
def register(body: RegisterIn, ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        w = s.scalars(select(Worker).where(Worker.name == body.name)).first()
        requeued = 0
        if w is None:
            w = Worker(name=body.name, registered_at=now)
            s.add(w)
            s.flush()
        else:
            requeued = sch.requeue_worker_tasks(s, w.id, ctx.settings, now)
            w.registered_at = now
            w.pending_commands = []
        _apply_inventory(w, body.node_types, body.object_info_hash)
        w.os = body.os
        w.agent_version = body.agent_version
        w.comfyui_version = body.comfyui_version
        w.comfyui_mode = body.comfyui_mode
        w.comfyui_state = body.comfyui_state
        w.comfyui_url = body.comfyui_url
        w.gpus = body.gpus
        w.status = "online"
        w.last_heartbeat_at = now
        needed = bool(body.object_info_hash) and s.get(ObjectInfoBlob, body.object_info_hash) is None
        return {
            "worker_id": w.id,
            "object_info_needed": needed,
            "requeued_tasks": requeued,
            **_control(w, ctx),
        }


def _apply_inventory(w: Worker, node_types: list[str], object_info_hash: str) -> None:
    w.node_types = sorted(set(node_types))
    w.object_info_hash = object_info_hash


def _control(w: Worker, ctx: Context) -> dict[str, Any]:
    return {
        "mode": w.mode,
        "comfyui_desired": w.comfyui_desired,
        "launch_version": w.launch_version,
        "heartbeat_interval_sec": ctx.settings.heartbeat_interval_sec,
    }


@router.put("/object_info/{digest}", dependencies=[Depends(require_worker_token)])
async def put_object_info(digest: str, request: Request, ctx: Context = Depends(get_ctx)):
    """上傳 gzip 後的 /object_info；hash 是未壓縮 JSON 的 sha256。"""
    content = await request.body()
    try:
        raw = gzip.decompress(content)
        json.loads(raw)
    except Exception:
        raise HTTPException(422, "內容必須是 gzip 的 JSON")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise HTTPException(422, "hash 不符")
    with ctx.db.write() as s:
        if s.get(ObjectInfoBlob, digest) is None:
            s.add(ObjectInfoBlob(hash=digest, content=content))
    return {"ok": True}


class InventoryIn(BaseModel):
    node_types: list[str]
    object_info_hash: str = ""
    comfyui_version: str = ""
    comfyui_url: str = ""  # 套用新參數可能換了 port


@router.post("/inventory")
def inventory(body: InventoryIn, worker_id: str = Depends(current_worker), ctx: Context = Depends(get_ctx)):
    with ctx.db.write() as s:
        w = _load_worker(s, worker_id)
        _apply_inventory(w, body.node_types, body.object_info_hash)
        if body.comfyui_version:
            w.comfyui_version = body.comfyui_version
        if body.comfyui_url:
            w.comfyui_url = body.comfyui_url
        needed = bool(body.object_info_hash) and s.get(ObjectInfoBlob, body.object_info_hash) is None
        return {"object_info_needed": needed}


class TaskReport(BaseModel):
    task_id: str
    attempt_id: str = ""
    progress: float = 0.0
    current_node: str | None = None


class HeartbeatIn(BaseModel):
    comfyui_state: str
    gpus: list[dict[str, Any]] = Field(default_factory=list)
    launch_version: int = 0
    launch_error: dict[str, Any] | None = None
    task: TaskReport | None = None


@router.post("/heartbeat")
def heartbeat(body: HeartbeatIn, worker_id: str = Depends(current_worker), ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        w = _load_worker(s, worker_id)
        w.status = "online"
        w.last_heartbeat_at = now
        w.comfyui_state = body.comfyui_state
        w.gpus = body.gpus
        w.launch_applied_version = body.launch_version
        w.launch_error = body.launch_error
        commands = list(w.pending_commands or [])
        w.pending_commands = []
        if body.task is not None:
            t = s.get(Task, body.task.task_id)
            if t is not None and t.lease_worker_id == w.id and t.status in ACTIVE_STATES:
                sch.extend_lease(t, ctx.settings, now)
                t.progress = max(0.0, min(1.0, body.task.progress))
                t.current_node = body.task.current_node
                t.updated_at = now
                job = s.get(Job, t.job_id)
                job.updated_at = now  # 進度變了，Nuke 輪詢才拿得到
            else:
                # 已經不是它的（lease 被收回、已取消）：要它中斷，避免兩台寫同一批輸出（§8.2）
                commands.append({"type": "cancel", "task_id": body.task.task_id, "reason": "not_owner"})
        held = sch.held_task(s, w.id)
        if held is not None and held.cancel_requested_at is not None:
            commands.append({"type": "cancel", "task_id": held.id, "reason": "canceled"})
        return {**_control(w, ctx), "commands": commands}


@router.post("/lease")
def lease(worker_id: str = Depends(current_worker), ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        w = _load_worker(s, worker_id)
        got = sch.lease(s, w, ctx.settings, now)
        if got is None:
            return Response(status_code=204)
        task, attempt = got
        return {
            "task_id": task.id,
            "attempt_id": attempt.id,
            "job_id": task.job_id,
            "prompt_id": task.prompt_id,
            "prompt": task.prompt,
            "extra_data": task.extra_data,
            "lease_sec": ctx.settings.lease_sec,
        }


def _owned_task(s, task_id: str, worker_id: str) -> Task:
    t = s.get(Task, task_id)
    if t is None or t.lease_worker_id != worker_id or t.status not in ACTIVE_STATES:
        raise HTTPException(409, "這個 task 已經不是你的")
    return t


@router.post("/tasks/{task_id}/started")
def task_started(task_id: str, worker_id: str = Depends(current_worker), ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        t = _owned_task(s, task_id, worker_id)
        sch.extend_lease(t, ctx.settings, now)
        sch.mark_started(s, t, now)
        return {"ok": True, "cancel": t.cancel_requested_at is not None}


@router.post("/tasks/{task_id}/complete")
def task_complete(task_id: str, worker_id: str = Depends(current_worker), ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        t = _owned_task(s, task_id, worker_id)
        sch.mark_completed(s, t, now)
        return {"ok": True}


class FailIn(BaseModel):
    error_code: str = "internal"
    message: str = ""
    detail: str = ""


@router.post("/tasks/{task_id}/fail")
def task_fail(task_id: str, body: FailIn, worker_id: str = Depends(current_worker), ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        t = _owned_task(s, task_id, worker_id)
        sch.mark_failed(s, t, worker_id, body.error_code, body.message, body.detail, ctx.settings, now)
        return {"ok": True, "status": t.status}


@router.get("/launch_config")
def get_launch_config(worker_id: str = Depends(current_worker), ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        w = _load_worker(s, worker_id)
        return {"version": w.launch_version, **effective_launch(s, w.id)}


def effective_launch(s, worker_id: str) -> dict[str, Any]:
    default = s.get(LaunchConfig, "default")
    own = s.get(LaunchConfig, worker_id)
    as_dict = lambda c: {"args": c.args, "env": c.env} if c else {}
    return launch_mod.effective(as_dict(default), as_dict(own))
