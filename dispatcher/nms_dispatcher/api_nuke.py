"""Nuke 用的 API（docs/DESIGN.md §7.4，`/api/v1`，不需驗證，N10）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from . import __version__
from . import scheduling as sch
from .context import Context, get_ctx, iso, parse_iso
from .models import Job, Pool, Task, TaskAttempt, Worker, WorkerPool
from .serialize import attempt_dict, job_dict, task_dict, worker_dict

router = APIRouter(prefix="/api/v1", tags=["nuke"])


class TaskIn(BaseModel):
    prompt_id: str = Field(min_length=1, max_length=100)
    prompt: dict[str, Any]
    extra_data: dict[str, Any] = Field(default_factory=dict)
    frame_first: int | None = None
    frame_last: int | None = None


class JobIn(BaseModel):
    nfy_job_id: str = Field(min_length=1, max_length=200)
    name: str = ""
    submitted_by: str = ""
    submitter_host: str = ""
    priority: int = Field(50, ge=0, le=100)
    pool_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    tasks: list[TaskIn] = Field(min_length=1)


def _job_with_tasks(s, job: Job) -> dict:
    tasks = s.scalars(select(Task).where(Task.job_id == job.id).order_by(Task.index)).all()
    return job_dict(job, _task_dicts(s, tasks))


def _task_dicts(s, tasks) -> list[dict]:
    """task 清單＋目前的 Worker＋最後一次嘗試的 Worker（已結束的 task 也看得到在哪台算，§9.4）。"""
    last = _last_attempt_workers(s, [t.id for t in tasks])
    workers = _workers_by_id(s, {t.lease_worker_id for t in tasks if t.lease_worker_id} | set(last.values()))
    return [task_dict(t, workers.get(t.lease_worker_id), last_worker=workers.get(last.get(t.id))) for t in tasks]


def _last_attempt_workers(s, task_ids: list[str]) -> dict[str, str]:
    if not task_ids:
        return {}
    out: dict[str, str] = {}
    rows = s.execute(
        select(TaskAttempt.task_id, TaskAttempt.worker_id)
        .where(TaskAttempt.task_id.in_(task_ids))
        .order_by(TaskAttempt.started_at)
    ).all()
    for task_id, worker_id in rows:  # 依時間排序，後面的覆蓋前面的
        if worker_id:
            out[task_id] = worker_id
    return out


def _workers_by_id(s, ids: set) -> dict[str, Worker]:
    if not ids:
        return {}
    return {w.id: w for w in s.scalars(select(Worker).where(Worker.id.in_(ids)))}


@router.get("/ping")
def ping(ctx: Context = Depends(get_ctx)):
    """送出面板顯示 Farm 狀態用：在線／閒置的 Worker 數、排隊與執行中的 task 數。"""
    with ctx.db.read() as s:
        workers = s.scalars(select(Worker).where(Worker.status == "online", Worker.mode == "active")).all()
        busy = set(
            s.scalars(select(Task.lease_worker_id).where(Task.status.in_(sch.ACTIVE_STATES)))
        )
        queued = s.scalar(select(func.count()).select_from(Task).where(Task.status == sch.QUEUED)) or 0
    return {
        "ok": True,
        "service": "nukomfyms-dispatcher",
        "version": __version__,
        "server_time": iso(ctx.now()),
        "workers_online": len(workers),
        "workers_idle": sum(1 for w in workers if w.id not in busy),
        "tasks_queued": queued,
        "tasks_running": len(busy),
    }


@router.get("/object_info")
def object_info(ctx: Context = Depends(get_ctx)):
    return ctx.merged_object_info()


@router.get("/object_info/{node_type}")
def object_info_one(node_type: str, ctx: Context = Depends(get_ctx)):
    """跟 ComfyUI 的 `/object_info/{type}` 同格式（上游 fetch_object_info 的備援路徑）。"""
    info = ctx.merged_object_info().get(node_type)
    return {node_type: info} if info is not None else {}


@router.post("/jobs", status_code=201)
def create_job(body: JobIn, response: Response, ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        existing = s.scalars(select(Job).where(Job.nfy_job_id == body.nfy_job_id)).first()
        if existing is not None:
            response.status_code = 200
            return {**_job_with_tasks(s, existing), "warnings": []}
        prompt_ids = [t.prompt_id for t in body.tasks]
        if len(set(prompt_ids)) != len(prompt_ids):
            raise HTTPException(422, "同一個 job 裡的 prompt_id 重複")
        dup = s.scalars(select(Task.prompt_id).where(Task.prompt_id.in_(prompt_ids))).first()
        if dup:
            raise HTTPException(409, f"prompt_id 已被其他 job 使用：{dup}")
        known_pools = set(s.scalars(select(Pool.id)))
        unknown = [p for p in body.pool_ids if p not in known_pools]
        if unknown:
            raise HTTPException(422, f"沒有這些 pool：{unknown}")

        firsts = [t.frame_first for t in body.tasks if t.frame_first is not None]
        lasts = [t.frame_last for t in body.tasks if t.frame_last is not None]
        job = Job(
            nfy_job_id=body.nfy_job_id,
            name=body.name,
            submitted_by=body.submitted_by,
            submitter_host=body.submitter_host,
            priority=body.priority,
            pool_ids=list(body.pool_ids),
            frame_first=min(firsts) if firsts else None,
            frame_last=max(lasts) if lasts else None,
            meta=body.metadata,
            created_at=now,
            updated_at=now,
        )
        s.add(job)
        s.flush()
        all_nodes: set[str] = set()
        for i, t in enumerate(body.tasks):
            nodes = sch.required_nodes(t.prompt)
            all_nodes.update(nodes)
            s.add(
                Task(
                    job_id=job.id,
                    index=i,
                    prompt_id=t.prompt_id,
                    prompt=t.prompt,
                    extra_data=t.extra_data,
                    required_nodes=nodes,
                    frame_first=t.frame_first,
                    frame_last=t.frame_last,
                    priority=body.priority,
                    pool_ids=list(body.pool_ids),
                    queued_at=now,
                    max_attempts=ctx.settings.max_attempts,
                    updated_at=now,
                )
            )
        s.flush()
        sch.refresh_job(s, job.id, now)
        warnings = []
        if sch.compatible_worker_count(s, sorted(all_nodes), body.pool_ids, ctx.settings) == 0:
            warnings.append({"code": "no_compatible_worker", "message": "目前沒有算圖機具備這個 workflow 需要的節點；job 會先排隊"})
        return {**_job_with_tasks(s, job), "warnings": warnings}


@router.get("/jobs")
def list_jobs(
    submitted_by: str | None = None,
    status: str | None = None,
    updated_since: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
    with_tasks: bool = False,
    ctx: Context = Depends(get_ctx),
):
    """`server_time` 給下一次輪詢當 `updated_since`（N13）。"""
    server_time = ctx.now()
    with ctx.db.read() as s:
        q = select(Job)
        if submitted_by:
            q = q.where(Job.submitted_by == submitted_by)
        if status:
            q = q.where(Job.status.in_(status.split(",")))
        if updated_since:
            try:
                q = q.where(Job.updated_at >= parse_iso(updated_since))
            except ValueError:
                raise HTTPException(422, "updated_since 格式錯誤")
        jobs = s.scalars(q.order_by(Job.created_at.desc()).limit(limit)).all()
        items = [_job_with_tasks(s, j) if with_tasks else job_dict(j) for j in jobs]
    return {"jobs": items, "server_time": iso(server_time)}


def _get_job(s, job_id: str) -> Job:
    job = s.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "沒有這個 job")
    return job


def _get_task(s, task_id: str) -> Task:
    task = s.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "沒有這個 task")
    return task


@router.get("/jobs/{job_id}")
def get_job(job_id: str, ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        return _job_with_tasks(s, _get_job(s, job_id))


def _job_action(job_id: str, ctx: Context, fn) -> dict:
    now = ctx.now()
    with ctx.db.write() as s:
        job = _get_job(s, job_id)
        for t in s.scalars(select(Task).where(Task.job_id == job.id)).all():
            fn(s, t, now)
        sch.refresh_job(s, job.id, now)
        return _job_with_tasks(s, job)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, ctx: Context = Depends(get_ctx)):
    return _job_action(job_id, ctx, sch.request_cancel)


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, ctx: Context = Depends(get_ctx)):
    return _job_action(job_id, ctx, lambda s, t, now: sch.retry(s, t, ctx.settings, now))


@router.post("/jobs/{job_id}/suspend")
def suspend_job(job_id: str, ctx: Context = Depends(get_ctx)):
    return _job_action(job_id, ctx, sch.suspend)


@router.post("/jobs/{job_id}/resume")
def resume_job(job_id: str, ctx: Context = Depends(get_ctx)):
    return _job_action(job_id, ctx, sch.resume)


class PriorityIn(BaseModel):
    priority: int = Field(ge=0, le=100)


@router.post("/jobs/{job_id}/priority")
def set_priority(job_id: str, body: PriorityIn, ctx: Context = Depends(get_ctx)):
    """誰都能改（N11：合成師之間自行協調），同步到這個 job 的所有 task。"""
    now = ctx.now()
    with ctx.db.write() as s:
        job = _get_job(s, job_id)
        job.priority = body.priority
        job.updated_at = now
        s.execute(update(Task).where(Task.job_id == job_id).values(priority=body.priority, updated_at=now))
        return _job_with_tasks(s, job)


@router.get("/tasks")
def list_tasks(prompt_ids: str = Query(..., min_length=1), ctx: Context = Depends(get_ctx)):
    """依 prompt_id 查 task（逗號分隔，最多 200 個）。Nuke 用來同步本機紀錄、判斷輸入快取是否還在用。"""
    ids = [p for p in prompt_ids.split(",") if p][:200]
    with ctx.db.read() as s:
        tasks = s.scalars(select(Task).where(Task.prompt_id.in_(ids))).all()
        return {"tasks": _task_dicts(s, tasks)}


@router.get("/tasks/{task_id}")
def get_task(task_id: str, ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        t = _get_task(s, task_id)
        worker = s.get(Worker, t.lease_worker_id) if t.lease_worker_id else None
        attempts = s.scalars(
            select(TaskAttempt).where(TaskAttempt.task_id == t.id).order_by(TaskAttempt.started_at)
        ).all()
        return {**task_dict(t, worker, full=True), "attempts": [attempt_dict(a) for a in attempts]}


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        t = _get_task(s, task_id)
        sch.request_cancel(s, t, now)
        return task_dict(t)


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: str, ctx: Context = Depends(get_ctx)):
    now = ctx.now()
    with ctx.db.write() as s:
        t = _get_task(s, task_id)
        if not sch.retry(s, t, ctx.settings, now):
            raise HTTPException(409, "只有失敗或已取消的 task 可以重試")
        return task_dict(t)


@router.get("/workers")
def list_workers(ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        pools = {p.id: p.name for p in s.scalars(select(Pool))}
        memberships: dict[str, list] = {}
        for wp in s.scalars(select(WorkerPool).order_by(WorkerPool.position)):
            memberships.setdefault(wp.worker_id, []).append({"id": wp.pool_id, "name": pools.get(wp.pool_id, "")})
        workers = s.scalars(select(Worker).order_by(Worker.name)).all()
        held = {
            t.lease_worker_id: t
            for t in s.scalars(select(Task).where(Task.status.in_(("assigned", "running"))))
        }
        jobs = {}
        job_ids = {t.job_id for t in held.values()}
        if job_ids:
            jobs = {j.id: j for j in s.scalars(select(Job).where(Job.id.in_(job_ids)))}
        out = []
        for w in workers:
            d = worker_dict(w, memberships.get(w.id))
            t = held.get(w.id)
            j = jobs.get(t.job_id) if t else None
            d["task"] = {"id": t.id, "job_id": t.job_id, "progress": t.progress, "status": t.status,
                         "frame_first": t.frame_first, "frame_last": t.frame_last,
                         "job_name": j.name if j else "", "submitted_by": j.submitted_by if j else ""} if t else None
            out.append(d)
        return {"workers": out}


@router.get("/pools")
def list_pools(ctx: Context = Depends(get_ctx)):
    with ctx.db.read() as s:
        return {"pools": [{"id": p.id, "name": p.name, "description": p.description} for p in s.scalars(select(Pool).order_by(Pool.name))]}
