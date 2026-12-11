"""資料表（docs/DESIGN.md §7.1、§8.4）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON, datetime: DateTime}


# Task 狀態（§7.3）
QUEUED, ASSIGNED, RUNNING = "queued", "assigned", "running"
COMPLETED, FAILED, CANCELED, SUSPENDED = "completed", "failed", "canceled", "suspended"
ACTIVE_STATES = (ASSIGNED, RUNNING)
TERMINAL_STATES = (COMPLETED, FAILED, CANCELED)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    nfy_job_id: Mapped[str] = mapped_column(String(200), unique=True)
    name: Mapped[str] = mapped_column(String(500), default="")
    submitted_by: Mapped[str] = mapped_column(String(200), default="", index=True)
    submitter_host: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default=QUEUED, index=True)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    pool_ids: Mapped[list[Any]] = mapped_column(default=list)
    frame_first: Mapped[int | None] = mapped_column(Integer, nullable=True)
    frame_last: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column("metadata", default=dict)
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    updated_at: Mapped[datetime] = mapped_column(index=True)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_sched", "status", "priority", "queued_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    index: Mapped[int] = mapped_column(Integer, default=0)
    prompt_id: Mapped[str] = mapped_column(String(100), unique=True)
    prompt: Mapped[dict[str, Any]]
    extra_data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    required_nodes: Mapped[list[Any]] = mapped_column(default=list)
    frame_first: Mapped[int | None] = mapped_column(Integer, nullable=True)
    frame_last: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=QUEUED)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    pool_ids: Mapped[list[Any]] = mapped_column(default=list)
    queued_at: Mapped[datetime]
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    excluded_worker_ids: Mapped[list[Any]] = mapped_column(default=list)
    lease_worker_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    current_node: Mapped[str | None] = mapped_column(String(200), nullable=True)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    updated_at: Mapped[datetime]


class TaskAttempt(Base):
    __tablename__ = "task_attempts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    worker_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(20), default=ASSIGNED)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)


class Worker(Base):
    __tablename__ = "workers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="online")  # online／offline
    mode: Mapped[str] = mapped_column(String(20), default="active")  # active／draining／disabled
    os: Mapped[str] = mapped_column(String(50), default="")
    agent_version: Mapped[str] = mapped_column(String(50), default="")
    comfyui_version: Mapped[str] = mapped_column(String(50), default="")
    comfyui_mode: Mapped[str] = mapped_column(String(20), default="managed")
    comfyui_state: Mapped[str] = mapped_column(String(20), default="stopped")
    comfyui_desired: Mapped[str] = mapped_column(String(20), default="running")
    comfyui_url: Mapped[str] = mapped_column(String(500), default="")
    gpus: Mapped[list[Any]] = mapped_column(default=list)
    node_types: Mapped[list[Any]] = mapped_column(default=list)
    object_info_hash: Mapped[str] = mapped_column(String(64), default="")
    pending_commands: Mapped[list[Any]] = mapped_column(default=list)
    launch_version: Mapped[int] = mapped_column(Integer, default=1)
    launch_applied_version: Mapped[int] = mapped_column(Integer, default=0)
    launch_error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(nullable=True)
    registered_at: Mapped[datetime]


class ObjectInfoBlob(Base):
    __tablename__ = "object_info_blobs"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)  # gzip 後的 /object_info JSON


class Pool(Base):
    __tablename__ = "pools"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")


class WorkerPool(Base):
    __tablename__ = "worker_pools"

    worker_id: Mapped[str] = mapped_column(ForeignKey("workers.id", ondelete="CASCADE"), primary_key=True)
    pool_id: Mapped[str] = mapped_column(ForeignKey("pools.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class LaunchConfig(Base):
    """ComfyUI 啟動參數（§8.4）。scope = "default" 或 worker id。"""

    __tablename__ = "launch_configs"

    scope: Mapped[str] = mapped_column(String(36), primary_key=True)
    args: Mapped[dict[str, Any]] = mapped_column(default=dict)
    env: Mapped[dict[str, Any]] = mapped_column(default=dict)
    updated_at: Mapped[datetime]
