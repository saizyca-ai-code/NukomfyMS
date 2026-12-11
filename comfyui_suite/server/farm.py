"""NukomfyMS：這台 ComfyUI 是否由 Farm 的 Worker 管理（docs/DESIGN.md N24）。

Worker 以 managed 模式啟動 ComfyUI 時帶環境變數 `NUKOMFYMS_WORKER=<worker 名稱>`；
attach 模式由管理者自己在 ComfyUI 的啟動環境設定。有這個變數時，可用狀態與
重啟改由 Dispatcher 管理（Render Nodes 的排空／停用、重啟 ComfyUI）。
"""
from __future__ import annotations

import os

ENV_NAME = "NUKOMFYMS_WORKER"
REASON = "farm_managed"
MESSAGE = ("This machine is managed by the NukomfyMS Farm. "
           "Use Render Manager > Farm > Render Nodes instead.")


def worker_name() -> str:
    return (os.environ.get(ENV_NAME) or "").strip()


def managed() -> bool:
    return bool(worker_name())
