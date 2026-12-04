"""API 回傳格式。"""

from __future__ import annotations

from typing import Any

from .context import iso
from .models import Job, Task, TaskAttempt, Worker


def task_dict(
    t: Task, worker: Worker | None = None, full: bool = False, last_worker: Worker | None = None
) -> dict[str, Any]:
    d = {
        "id": t.id,
        "job_id": t.job_id,
        "index": t.index,
        "prompt_id": t.prompt_id,
        "frame_first": t.frame_first,
        "frame_last": t.frame_last,
        "status": t.status,
        "priority": t.priority,
        "attempt_count": t.attempt_count,
        "max_attempts": t.max_attempts,
        "progress": t.progress,
        "current_node": t.current_node,
        "cancel_requested": t.cancel_requested_at is not None,
        "error": t.error,
        "worker": {"id": worker.id, "name": worker.name, "comfyui_url": worker.comfyui_url} if worker else None,
        "last_worker": {"id": last_worker.id, "name": last_worker.name} if last_worker else None,
        "queued_at": iso(t.queued_at),
        "started_at": iso(t.started_at),
        "finished_at": iso(t.finished_at),
        "updated_at": iso(t.updated_at),
    }
    if full:
        d["prompt"] = t.prompt
        d["extra_data"] = t.extra_data
        d["required_nodes"] = t.required_nodes
        d["excluded_worker_ids"] = t.excluded_worker_ids
    return d


def job_dict(j: Job, tasks: list[dict] | None = None) -> dict[str, Any]:
    d = {
        "id": j.id,
        "nfy_job_id": j.nfy_job_id,
        "name": j.name,
        "submitted_by": j.submitted_by,
        "submitter_host": j.submitter_host,
        "status": j.status,
        "priority": j.priority,
        "pool_ids": j.pool_ids,
        "frame_first": j.frame_first,
        "frame_last": j.frame_last,
        "metadata": j.meta,
        "created_at": iso(j.created_at),
        "started_at": iso(j.started_at),
        "finished_at": iso(j.finished_at),
        "updated_at": iso(j.updated_at),
    }
    if tasks is not None:
        d["tasks"] = tasks
        d["progress"] = sum(t["progress"] for t in tasks) / len(tasks) if tasks else 0.0
    return d


def attempt_dict(a: TaskAttempt) -> dict[str, Any]:
    return {
        "id": a.id,
        "worker_id": a.worker_id,
        "status": a.status,
        "error_code": a.error_code,
        "error_message": a.error_message,
        "error_detail": a.error_detail,
        "started_at": iso(a.started_at),
        "finished_at": iso(a.finished_at),
    }


def worker_dict(w: Worker, pools: list[dict] | None = None) -> dict[str, Any]:
    return {
        "id": w.id,
        "name": w.name,
        "status": w.status,
        "mode": w.mode,
        "os": w.os,
        "agent_version": w.agent_version,
        "comfyui_version": w.comfyui_version,
        "comfyui_mode": w.comfyui_mode,
        "comfyui_state": w.comfyui_state,
        "comfyui_desired": w.comfyui_desired,
        "comfyui_url": w.comfyui_url,
        "gpus": w.gpus,
        "node_count": len(w.node_types or []),
        "pools": pools or [],
        "launch_version": w.launch_version,
        "launch_applied_version": w.launch_applied_version,
        "launch_error": w.launch_error,
        "last_heartbeat_at": iso(w.last_heartbeat_at),
        "registered_at": iso(w.registered_at),
    }
