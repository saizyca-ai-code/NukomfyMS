"""執行一個 task（docs/DESIGN.md §8.3）。

送進 ComfyUI 的是 Nuke 產生的 API prompt、prompt_id、extra_data，原封不動（N6）。
輸出由 NukomfyWrite 直接寫到共享磁碟（N5），這裡不處理檔案。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from .comfy import ComfyClient, ComfyHTTPError, ComfyUnavailable, WebSocketClosed, receive_json
from .dispatcher import DispatcherClient, DispatcherError, DispatcherUnavailable

log = logging.getLogger("nms.task")

# 中斷後等 ComfyUI 回報結束的時間
INTERRUPT_WAIT_SEC = 30
# WebSocket 斷線後改用 /history 輪詢；ComfyUI 連續這麼久沒回應就算當掉
LOST_AFTER_SEC = 30


class Progress:
    """整體進度 = (已完成節點 + 目前節點的 value/max) / 需執行的節點數。cached 節點算完成。"""

    def __init__(self, total: int):
        self.total = max(total, 1)
        self.done: set[str] = set()
        self.current: str | None = None
        self.fraction = 0.0

    def cached(self, nodes: list[str]) -> None:
        self.done.update(str(n) for n in nodes)

    def executing(self, node: str | None) -> None:
        if self.current and self.current != node:
            self.done.add(self.current)
        self.current = str(node) if node is not None else None
        self.fraction = 0.0

    def step(self, node: str | None, value: float, maximum: float) -> None:
        if node is not None and str(node) != self.current:
            self.executing(node)
        self.fraction = value / maximum if maximum else 0.0

    @property
    def value(self) -> float:
        done = len(self.done - {self.current}) if self.current else len(self.done)
        return min(0.99, (done + self.fraction) / self.total)


@dataclass
class Outcome:
    kind: str  # success／error／interrupted／lost
    detail: dict[str, Any] = field(default_factory=dict)
    code: str = "internal"  # kind == error 時的錯誤分類


# ------------------------------------------------------------ 錯誤分類（§9.4）

MODEL_EXTS = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx", ".sft")


def classify_rejection(body: Any) -> tuple[str, str]:
    """ComfyUI 拒絕 `POST /prompt`（驗證失敗）→ (錯誤分類, 訊息)。

    - missing_node：這台沒有 prompt 用到的節點類別
    - missing_model：模型清單裡沒有指定的檔案（`value_not_in_list` 且值是模型檔）
    - invalid_input：其他驗證錯誤（prompt 本身的問題，不重試）
    """
    if not isinstance(body, dict):
        return "invalid_input", "ComfyUI 拒絕執行這個 prompt"
    err = body.get("error") or {}
    if isinstance(err, str):
        err = {"message": err}
    etype = str(err.get("type") or "")
    emsg = str(err.get("message") or "")
    if etype == "missing_node_type" or (etype == "invalid_prompt" and "does not exist" in emsg):
        return "missing_node", "這台算圖機沒有節點：{}".format(emsg or etype)
    missing_models = []
    for node in (body.get("node_errors") or {}).values():
        for e in (node or {}).get("errors") or []:
            extra = e.get("extra_info") or {}
            value = str(extra.get("received_value") or "")
            if e.get("type") == "value_not_in_list" and value.lower().endswith(MODEL_EXTS):
                missing_models.append(value)
    if missing_models:
        return "missing_model", "這台算圖機沒有模型：{}".format("、".join(sorted(set(missing_models))))
    summary = summarize_node_errors(body.get("node_errors"))
    return "invalid_input", "ComfyUI 拒絕執行這個 prompt：{}".format(summary or emsg or etype or "驗證失敗")


def summarize_node_errors(node_errors: Any, limit: int = 3, width: int = 200) -> str:
    """`node_errors` 整理成一行：「節點 20 ImageScale：upscale_method: 512 not in [...]」。"""
    if not isinstance(node_errors, dict):
        return ""
    items = []
    for node_id, node in node_errors.items():
        node = node or {}
        for e in node.get("errors") or []:
            text = str(e.get("details") or e.get("message") or e.get("type") or "")
            if len(text) > width:
                text = text[:width] + "…"
            items.append("節點 {} {}：{}".format(node_id, node.get("class_type") or "", text))
    if not items:
        return ""
    more = "；另外 {} 項".format(len(items) - limit) if len(items) > limit else ""
    return "；".join(items[:limit]) + more


def is_oom(data: dict[str, Any]) -> bool:
    """`execution_error` 是不是顯示卡／記憶體不足。"""
    text = "{} {}".format(data.get("exception_type") or "", data.get("exception_message") or "").lower()
    return "outofmemory" in text.replace(" ", "") or "out of memory" in text or "allocation on device" in text


class TaskRun:
    def __init__(self, bundle: dict[str, Any]):
        self.task_id: str = bundle["task_id"]
        self.attempt_id: str = bundle["attempt_id"]
        self.prompt_id: str = bundle["prompt_id"]
        self.prompt: dict[str, Any] = bundle["prompt"]
        self.extra_data: dict[str, Any] = bundle.get("extra_data") or {}
        self.progress = Progress(len(self.prompt))
        self.cancel_reason: str | None = None
        self.refresh_inventory = False  # 缺節點／模型時，做完要重新回報 inventory
        self._cancel = asyncio.Event()
        self.finished = asyncio.Event()

    def report(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "attempt_id": self.attempt_id,
            "progress": self.progress.value,
            "current_node": self.progress.current,
        }

    def request_cancel(self, reason: str) -> None:
        """reason：canceled（使用者取消）、preempted（管理者強制）、not_owner（已不是這台的）、comfy_crash。"""
        if self.cancel_reason is None:
            self.cancel_reason = reason
        self._cancel.set()

    # ------------------------------------------------------------ 執行

    async def run(self, comfy: ComfyClient, dispatcher: DispatcherClient) -> None:
        try:
            outcome = await self._execute(comfy, dispatcher)
            if outcome is not None and outcome.kind == "error" and outcome.code == "oom":
                log.warning("task %s 記憶體不足，先請 ComfyUI 釋放記憶體", self.task_id)
                await comfy.free()
            if outcome is not None:
                await self._report(dispatcher, outcome)
        except Exception as exc:  # 不讓單一 task 的錯誤拖垮 Worker
            log.exception("task %s 執行時發生未預期的錯誤", self.task_id)
            await self._send(dispatcher, "fail", "internal", f"Worker 內部錯誤：{exc}", "")
        finally:
            self.finished.set()

    async def _execute(self, comfy: ComfyClient, dispatcher: DispatcherClient) -> Outcome | None:
        log.info("開始 task %s（prompt %s）", self.task_id, self.prompt_id)
        try:
            async with comfy.connect_ws(self.attempt_id) as ws:
                try:
                    await comfy.queue_prompt(self.prompt, self.prompt_id, self.extra_data, self.attempt_id)
                except ComfyHTTPError as exc:
                    code, message = classify_rejection(exc.body)
                    if code in ("missing_node", "missing_model"):
                        self.refresh_inventory = True
                    return Outcome("error", {"message": message, "detail": _dump(exc.body)}, code)
                except ComfyUnavailable as exc:
                    return Outcome("lost", {"message": str(exc)})
                try:
                    r = await dispatcher.started(self.task_id)
                    if r.get("cancel"):
                        self.request_cancel("canceled")
                except DispatcherError as exc:
                    if exc.status in (409, 410):
                        self.request_cancel("not_owner")
                except DispatcherUnavailable:
                    pass  # 心跳會接手；先繼續做
                try:
                    return await self._watch(ws, comfy)
                except WebSocketClosed as exc:
                    log.warning("ComfyUI WebSocket 中斷，改用 /history 確認結果：%s", exc)
        except WebSocketClosed as exc:
            return Outcome("lost", {"message": str(exc)})
        return await self._poll(comfy)

    async def _watch(self, ws, comfy: ComfyClient) -> Outcome:
        interrupted_at: float | None = None
        cancel_wait = asyncio.create_task(self._cancel.wait())
        recv: asyncio.Task | None = None
        try:
            while True:
                if recv is None:
                    recv = asyncio.create_task(receive_json(ws))
                timeout = None
                if interrupted_at is not None:
                    timeout = max(0.1, INTERRUPT_WAIT_SEC - (time.monotonic() - interrupted_at))
                waiters = {recv} if interrupted_at is not None else {recv, cancel_wait}
                done, _ = await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                if cancel_wait in done and interrupted_at is None:
                    interrupted_at = time.monotonic()
                    await comfy.interrupt(self.prompt_id)
                if recv not in done:
                    if interrupted_at is not None and time.monotonic() - interrupted_at >= INTERRUPT_WAIT_SEC:
                        return Outcome("interrupted", {"message": "中斷後 ComfyUI 沒有回應"})
                    continue
                msg, recv = recv.result(), None  # WebSocketClosed 在這裡往外丟
                if not msg:
                    continue
                outcome = self._handle(msg)
                if outcome is not None:
                    return outcome
        finally:
            cancel_wait.cancel()
            if recv is not None:
                recv.cancel()

    def _handle(self, msg: dict[str, Any]) -> Outcome | None:
        kind = msg.get("type")
        data = msg.get("data") or {}
        if data.get("prompt_id") not in (None, self.prompt_id):
            return None
        if kind == "execution_cached":
            self.progress.cached(data.get("nodes") or [])
        elif kind == "executing":
            if data.get("node") is None and data.get("prompt_id") == self.prompt_id:
                return Outcome("success")  # 舊版 ComfyUI 的結束訊號
            self.progress.executing(data.get("node"))
        elif kind == "progress":
            self.progress.step(data.get("node"), float(data.get("value", 0)), float(data.get("max", 1)))
        elif kind == "executed":
            self.progress.done.add(str(data.get("node")))
        elif kind == "execution_success":
            return Outcome("success")
        elif kind == "execution_error":
            return Outcome("error", {
                "message": f"{data.get('node_type', '')}：{data.get('exception_message', '')}".strip("："),
                "detail": _dump({k: data.get(k) for k in ("node_id", "node_type", "exception_type", "exception_message", "traceback")}),
            }, "oom" if is_oom(data) else "internal")
        elif kind == "execution_interrupted":
            return Outcome("interrupted")
        return None

    async def _poll(self, comfy: ComfyClient) -> Outcome:
        """WebSocket 斷線後用 /history 確認結果。"""
        unreachable_since: float | None = None
        interrupted = False
        missing = 0  # ComfyUI 有回應，但歷史與佇列裡都沒有這個 prompt（例如 ComfyUI 重啟過）
        while True:
            if self._cancel.is_set() and not interrupted:
                interrupted = True
                await comfy.interrupt(self.prompt_id)
            try:
                entry = await comfy.history(self.prompt_id)
                unreachable_since = None
            except (ComfyUnavailable, ComfyHTTPError) as exc:
                unreachable_since = unreachable_since or time.monotonic()
                if time.monotonic() - unreachable_since > LOST_AFTER_SEC:
                    return Outcome("lost", {"message": str(exc)})
                entry = None
            if entry:
                status = entry.get("status") or {}
                if status.get("completed") or status.get("status_str") == "success":
                    return Outcome("success")
                if status.get("status_str") == "error":
                    for name, data in status.get("messages") or []:
                        if name == "execution_interrupted":
                            return Outcome("interrupted")
                        if name == "execution_error":
                            return self._handle({"type": name, "data": data}) or Outcome("error")
                    return Outcome("error", {"message": "ComfyUI 回報錯誤"})
            elif unreachable_since is None:
                missing = missing + 1 if not await self._in_queue(comfy) else 0
                if missing >= 3:
                    return Outcome("lost", {"message": "ComfyUI 上找不到這個 prompt（可能重啟過）"})
            await asyncio.sleep(2)

    async def _in_queue(self, comfy: ComfyClient) -> bool:
        try:
            q = await comfy.queue_state()
        except (ComfyUnavailable, ComfyHTTPError):
            return True  # 不確定就當作還在
        for item in (q.get("queue_running") or []) + (q.get("queue_pending") or []):
            if len(item) > 1 and item[1] == self.prompt_id:
                return True
        return False

    # ------------------------------------------------------------ 回報

    async def _report(self, dispatcher: DispatcherClient, outcome: Outcome) -> None:
        reason = self.cancel_reason
        if reason == "not_owner":
            log.info("task %s 已經不是這台的，中斷後不回報", self.task_id)
            return
        if outcome.kind == "success":
            log.info("task %s 完成", self.task_id)
            await self._send(dispatcher, "complete")
            return
        if outcome.kind == "interrupted":
            code = {"canceled": "canceled", "preempted": "preempted", "comfy_crash": "comfy_crash"}.get(reason, "internal")
            message = {"canceled": "已取消", "preempted": "管理者中斷，重新排隊", "comfy_crash": "ComfyUI 當掉，重新排隊"}.get(
                reason, "在 ComfyUI 上被中斷")
        elif outcome.kind == "lost":
            code, message = "comfy_crash", "ComfyUI 沒有回應，重新排隊"
        else:
            code, message = outcome.code, outcome.detail.get("message") or "ComfyUI 執行失敗"
        log.warning("task %s 失敗（%s）：%s", self.task_id, code, message)
        await self._send(dispatcher, "fail", code, message, outcome.detail.get("detail", ""))

    async def _send(self, dispatcher: DispatcherClient, what: str, *args: str) -> None:
        for attempt in range(20):
            try:
                if what == "complete":
                    await dispatcher.complete(self.task_id)
                else:
                    await dispatcher.fail(self.task_id, *args)
                return
            except DispatcherError as exc:
                if exc.status in (409, 410):
                    log.info("task %s 已經不是這台的（%s），不回報", self.task_id, exc.status)
                    return
                log.warning("回報 task %s 失敗：%s", self.task_id, exc)
                return
            except DispatcherUnavailable as exc:
                log.warning("連不上 Dispatcher，3 秒後重試回報（%s）：%s", attempt + 1, exc)
                await asyncio.sleep(3)
        log.error("回報 task %s 失敗；lease 過期後 Dispatcher 會重新排隊", self.task_id)


def _dump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)[:20000]
    except (TypeError, ValueError):
        return str(value)[:20000]
