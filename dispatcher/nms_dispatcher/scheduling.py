"""排程與狀態轉換（docs/DESIGN.md §7.2、§7.3）。

這裡的函式都在呼叫端開好的寫入交易（`Database.write()`）裡執行，只改 ORM 物件，不 commit。
JSON 欄位一律指派新物件（不要原地修改 list／dict），SQLAlchemy 才會寫回。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .models import (
    ACTIVE_STATES,
    ASSIGNED,
    CANCELED,
    COMPLETED,
    FAILED,
    QUEUED,
    RUNNING,
    SUSPENDED,
    TERMINAL_STATES,
    Job,
    Task,
    TaskAttempt,
    Worker,
    WorkerPool,
)

# 錯誤分類（§7、§9.4）
# 不重試
NON_RETRYABLE = {"invalid_input"}
# 重新排隊但不算一次嘗試：管理者強制中斷；這台缺節點／模型（不是 task 的問題）
NOT_COUNTED = {"preempted", "missing_node", "missing_model"}
# 立刻排除這台、換台重試：記憶體不足、缺節點、缺模型
EXCLUDE_NOW = {"oom", "missing_node", "missing_model"}


def required_nodes(prompt: dict[str, Any]) -> list[str]:
    """API 格式 prompt 用到的節點類別。"""
    out = set()
    for node in prompt.values():
        if isinstance(node, dict) and isinstance(node.get("class_type"), str):
            out.add(node["class_type"])
    return sorted(out)


def normalize_os(raw: str) -> str:
    k = (raw or "").strip().lower()
    if k in ("win32", "windows", "nt"):
        return "windows"
    if k in ("darwin", "osx", "macos"):
        return "macos"
    if k.startswith("linux"):
        return "linux"
    return k


# ---------------------------------------------------------------- 比對條件


def worker_pool_positions(s: Session, worker_id: str) -> dict[str, int]:
    rows = s.execute(select(WorkerPool.pool_id, WorkerPool.position).where(WorkerPool.worker_id == worker_id))
    return {pool_id: pos for pool_id, pos in rows}


def pool_rank(task_pools: Iterable[str], positions: dict[str, int]) -> int | None:
    """Pool 順序（N12：優先服務）。回傳排序用的名次，None = 這台不能做。

    task 指定了 pool：取它和 Worker 共同的 pool 中排最前面的；沒有共同的 → 不能做。
    task 沒指定 pool：排在 Worker 所有 pool 之後。
    """
    task_pools = list(task_pools or [])
    if not task_pools:
        return max(positions.values()) + 1 if positions else 0
    common = [positions[p] for p in task_pools if p in positions]
    return min(common) if common else None


def worker_can_take_work(w: Worker, settings: Settings) -> bool:
    return (
        w.status == "online"
        and w.mode == "active"
        and w.comfyui_state == "running"
        and w.comfyui_desired == "running"
        and normalize_os(w.os) in settings.worker_os
    )


def task_fits_worker(t: Task, w: Worker) -> bool:
    if w.id in (t.excluded_worker_ids or []):
        return False
    return set(t.required_nodes or []) <= set(w.node_types or [])


def compatible_worker_count(s: Session, nodes: list[str], pool_ids: list[str], settings: Settings) -> int:
    """送出時的警告用：有幾台（未停用）Worker 做得了。"""
    count = 0
    for w in s.scalars(select(Worker).where(Worker.mode != "disabled")):
        if normalize_os(w.os) not in settings.worker_os:
            continue
        if not set(nodes) <= set(w.node_types or []):
            continue
        if pool_ids and pool_rank(pool_ids, worker_pool_positions(s, w.id)) is None:
            continue
        count += 1
    return count


# ---------------------------------------------------------------- lease


def held_task(s: Session, worker_id: str) -> Task | None:
    return s.scalars(
        select(Task).where(Task.lease_worker_id == worker_id, Task.status.in_(ACTIVE_STATES))
    ).first()


def lease(s: Session, w: Worker, settings: Settings, now: datetime) -> tuple[Task, TaskAttempt] | None:
    """挑一個 task 給這台（N14：一台一個 slot，手上有就不再給）。"""
    if not worker_can_take_work(w, settings) or held_task(s, w.id) is not None:
        return None
    positions = worker_pool_positions(s, w.id)
    candidates = []
    for t in s.scalars(select(Task).where(Task.status == QUEUED)):
        rank = pool_rank(t.pool_ids, positions)
        if rank is None or not task_fits_worker(t, w):
            continue
        candidates.append((rank, -t.priority, t.queued_at, t.index, t))
    if not candidates:
        return None
    candidates.sort(key=lambda c: c[:4])
    task = candidates[0][4]
    task.status = ASSIGNED
    task.lease_worker_id = w.id
    task.lease_expires_at = now + timedelta(seconds=settings.lease_sec)
    task.attempt_count += 1
    task.progress = 0.0
    task.current_node = None
    task.updated_at = now
    attempt = TaskAttempt(task_id=task.id, worker_id=w.id, status=ASSIGNED, started_at=now)
    s.add(attempt)
    s.flush()
    refresh_job(s, task.job_id, now)
    return task, attempt


def current_attempt(s: Session, task: Task) -> TaskAttempt | None:
    return s.scalars(
        select(TaskAttempt)
        .where(TaskAttempt.task_id == task.id, TaskAttempt.finished_at.is_(None))
        .order_by(TaskAttempt.started_at.desc())
    ).first()


def extend_lease(task: Task, settings: Settings, now: datetime) -> None:
    task.lease_expires_at = now + timedelta(seconds=settings.lease_sec)


# ---------------------------------------------------------------- 狀態轉換


def _release(task: Task) -> None:
    task.lease_worker_id = None
    task.lease_expires_at = None


def _close_attempt(s: Session, task: Task, status: str, now: datetime, code=None, message=None, detail=None):
    att = current_attempt(s, task)
    if att is not None:
        att.status = status
        att.finished_at = now
        att.error_code = code
        att.error_message = message
        att.error_detail = detail


def mark_started(s: Session, task: Task, now: datetime) -> None:
    if task.status == ASSIGNED:
        task.status = RUNNING
        task.started_at = task.started_at or now
        task.updated_at = now
        att = current_attempt(s, task)
        if att is not None:
            att.status = RUNNING
        refresh_job(s, task.job_id, now)


def mark_completed(s: Session, task: Task, now: datetime) -> None:
    task.status = COMPLETED
    task.progress = 1.0
    task.current_node = None
    task.error = None
    task.finished_at = now
    task.updated_at = now
    _close_attempt(s, task, COMPLETED, now)
    _release(task)
    refresh_job(s, task.job_id, now)


def mark_canceled(s: Session, task: Task, now: datetime) -> None:
    if task.status in ACTIVE_STATES:
        _close_attempt(s, task, CANCELED, now)
    task.status = CANCELED
    task.finished_at = now
    task.updated_at = now
    _release(task)
    refresh_job(s, task.job_id, now)


def mark_failed(
    s: Session,
    task: Task,
    worker_id: str | None,
    code: str,
    message: str,
    detail: str,
    settings: Settings,
    now: datetime,
) -> None:
    """一次嘗試失敗：依錯誤分類決定重排、排除該台或失敗（§7 錯誤分類）。"""
    _close_attempt(s, task, FAILED, now, code, message, detail)
    _release(task)
    task.updated_at = now
    task.error = {"code": code, "message": message, "detail": detail}

    if task.cancel_requested_at is not None:
        mark_canceled(s, task, now)
        return

    if code in NOT_COUNTED:
        task.attempt_count = max(0, task.attempt_count - 1)
    if worker_id and code in EXCLUDE_NOW:
        if worker_id not in task.excluded_worker_ids:
            task.excluded_worker_ids = [*task.excluded_worker_ids, worker_id]
    elif worker_id and code not in NOT_COUNTED:
        fails_here = s.scalars(
            select(TaskAttempt).where(
                TaskAttempt.task_id == task.id,
                TaskAttempt.worker_id == worker_id,
                TaskAttempt.status == FAILED,
                TaskAttempt.error_code.not_in(NOT_COUNTED),
            )
        ).all()
        if len(fails_here) >= settings.exclude_after_failures and worker_id not in task.excluded_worker_ids:
            task.excluded_worker_ids = [*task.excluded_worker_ids, worker_id]

    give_up = (
        code in NON_RETRYABLE
        or (code not in NOT_COUNTED and task.attempt_count >= task.max_attempts)
        or _all_workers_excluded(s, task)
    )
    if give_up:
        task.status = FAILED
        task.finished_at = now
    else:
        task.status = QUEUED  # queued_at 不變：保留原本的排隊順序
        task.progress = 0.0
        task.current_node = None
    refresh_job(s, task.job_id, now)


def _all_workers_excluded(s: Session, task: Task) -> bool:
    if not task.excluded_worker_ids:
        return False
    nodes = set(task.required_nodes or [])
    for w in s.scalars(select(Worker).where(Worker.mode != "disabled")):
        if w.id in task.excluded_worker_ids:
            continue
        if nodes <= set(w.node_types or []):
            return False
    return True


def request_cancel(s: Session, task: Task, now: datetime) -> None:
    if task.status in (QUEUED, SUSPENDED):
        mark_canceled(s, task, now)
    elif task.status in ACTIVE_STATES and task.cancel_requested_at is None:
        task.cancel_requested_at = now
        task.updated_at = now
        refresh_job(s, task.job_id, now)


def retry(s: Session, task: Task, settings: Settings, now: datetime) -> bool:
    if task.status not in (FAILED, CANCELED):
        return False
    task.status = QUEUED
    task.queued_at = now
    task.attempt_count = 0
    task.max_attempts = settings.max_attempts
    task.excluded_worker_ids = []
    task.cancel_requested_at = None
    task.error = None
    task.progress = 0.0
    task.current_node = None
    task.finished_at = None
    task.updated_at = now
    refresh_job(s, task.job_id, now)
    return True


def suspend(s: Session, task: Task, now: datetime) -> None:
    if task.status == QUEUED:
        task.status = SUSPENDED
        task.updated_at = now
        refresh_job(s, task.job_id, now)


def resume(s: Session, task: Task, now: datetime) -> None:
    if task.status == SUSPENDED:
        task.status = QUEUED
        task.updated_at = now
        refresh_job(s, task.job_id, now)


def aggregate_status(states: list[str]) -> str:
    """Job 狀態由 task 彙整（§7.3，依序判斷）。"""
    st = set(states)
    if st & {RUNNING, ASSIGNED}:
        return RUNNING
    if st and st == {COMPLETED}:
        return COMPLETED
    if QUEUED in st:
        return QUEUED
    if st and st <= {SUSPENDED, COMPLETED} and SUSPENDED in st:
        return SUSPENDED
    if FAILED in st:
        return FAILED
    return CANCELED


def refresh_job(s: Session, job_id: str, now: datetime) -> Job:
    job = s.get(Job, job_id)
    s.flush()
    tasks = s.scalars(select(Task).where(Task.job_id == job_id)).all()
    job.status = aggregate_status([t.status for t in tasks])
    if job.started_at is None and any(t.started_at for t in tasks):
        job.started_at = min(t.started_at for t in tasks if t.started_at)
    job.finished_at = now if job.status in TERMINAL_STATES else None
    job.updated_at = now
    return job


# ---------------------------------------------------------------- 背景收回


def reap(s: Session, settings: Settings, now: datetime) -> dict[str, int]:
    """收回過期的 lease（worker_lost），標記沒有心跳的 Worker 為 offline。"""
    expired = s.scalars(
        select(Task).where(Task.status.in_(ACTIVE_STATES), Task.lease_expires_at < now)
    ).all()
    for t in expired:
        mark_failed(s, t, t.lease_worker_id, "worker_lost", "算圖機失去聯繫，重新排隊", "", settings, now)
    cutoff = now - timedelta(seconds=settings.worker_offline_sec)
    offline = s.scalars(
        select(Worker).where(Worker.status == "online", Worker.last_heartbeat_at < cutoff)
    ).all()
    for w in offline:
        w.status = "offline"
    return {"expired": len(expired), "offline": len(offline)}


def requeue_worker_tasks(s: Session, worker_id: str, settings: Settings, now: datetime) -> int:
    """Worker 重新註冊（程式重啟）：它之前持有的 task 重新排隊。"""
    tasks = s.scalars(
        select(Task).where(Task.lease_worker_id == worker_id, Task.status.in_(ACTIVE_STATES))
    ).all()
    for t in tasks:
        mark_failed(s, t, worker_id, "worker_lost", "算圖機重新啟動，重新排隊", "", settings, now)
    return len(tasks)
