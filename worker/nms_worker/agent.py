"""Worker 主程式：註冊、心跳、管理 ComfyUI、領任務（docs/DESIGN.md §8）。

三個迴圈在同一個 event loop 上跑：
- 心跳：註冊（含斷線、被刪除後重新註冊）、回報狀態、接收指令。
- 監看：讓 ComfyUI 符合目標狀態（啟動、停止、套用新參數、當掉重啟），ComfyUI 就緒後回報 inventory。
- 領任務：有空就 lease，一次一個（N14）。
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import socket
import sys
import time
from typing import Any
from urllib.parse import urlparse

from . import __version__
from .comfy import ComfyClient, ComfyHTTPError, ComfyUnavailable, gpus_from_stats
from .config import Config
from .dispatcher import DispatcherClient, DispatcherError, DispatcherUnavailable
from .launch import LaunchConfig
from .process import ManagedComfy, StartupError
from .task import TaskRun

log = logging.getLogger("nms.agent")

LEASE_IDLE_SEC = 2
SUPERVISE_SEC = 2
HEALTH_FAILS_TO_RESTART = 3
START_RETRY_SEC = 30


class Agent:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.managed = cfg.comfyui_mode == "managed"
        self.dispatcher = DispatcherClient(cfg.dispatcher_url, cfg.worker_token)

        self.launch: LaunchConfig | None = LaunchConfig.load(cfg.launch_cache) if self.managed else None
        self.last_good: LaunchConfig | None = self.launch
        port = self.launch.port if self.launch else 8188
        self.comfy = ComfyClient(cfg.url if not self.managed else f"http://127.0.0.1:{port}")
        self.proc = (
            ManagedComfy(cfg.python, cfg.main, cfg.cwd, cfg.log_dir, self.comfy, cfg.startup_timeout_sec)
            if self.managed else None
        )

        # Dispatcher 給的控制狀態
        self.registered = False
        self.mode = "active"
        self.desired = "running"
        self.target_launch_version: int | None = None
        self.heartbeat_interval = 5.0

        # ComfyUI 與 task 狀態
        self.state = "stopped"
        self.health_fails = 0
        self.next_start_at = 0.0
        self.restart_requested = False
        self.failed_launch_version: int | None = None
        self.launch_error: dict[str, Any] | None = None
        self.inventory_dirty = True
        self.node_types: list[str] = []
        self.object_info_hash = ""
        self._object_info_gz: bytes | None = None
        self.comfyui_version = ""
        self.gpus: list[dict[str, Any]] = []
        self.run: TaskRun | None = None
        self._run_task: asyncio.Task | None = None

        self._stop = asyncio.Event()
        self._lifecycle = asyncio.Lock()

    # ================================================================ 執行

    async def run_forever(self) -> None:
        loops = [
            asyncio.create_task(self._heartbeat_loop(), name="heartbeat"),
            asyncio.create_task(self._supervise_loop(), name="supervise"),
            asyncio.create_task(self._work_loop(), name="work"),
        ]
        try:
            await self._stop.wait()
        finally:
            for t in loops:
                t.cancel()
            await asyncio.gather(*loops, return_exceptions=True)
            await self._shutdown()

    def stop(self) -> None:
        self._stop.set()

    async def _shutdown(self) -> None:
        run = self.run
        if run is not None:
            log.info("Worker 結束：中斷執行中的 task %s，重新排隊", run.task_id)
            run.request_cancel("preempted")
            try:
                await asyncio.wait_for(run.finished.wait(), 40)
            except TimeoutError:
                pass
        if self.proc is not None:
            await self.proc.stop()
        await self.comfy.close()
        await self.dispatcher.close()

    # ================================================================ Dispatcher

    @property
    def port(self) -> int:
        if self.managed:
            return self.launch.port if self.launch else 8188
        return urlparse(self.cfg.url).port or 80

    def public_url(self) -> str:
        if self.cfg.public_url:
            return self.cfg.public_url
        if not self.managed:
            u = urlparse(self.cfg.url)
            if u.hostname not in ("127.0.0.1", "localhost", "::1"):
                return self.cfg.url
        return f"http://{socket.gethostname()}:{self.port}"

    async def _register(self) -> None:
        info = {
            "name": self.cfg.name,
            "os": sys.platform,
            "agent_version": __version__,
            "comfyui_version": self.comfyui_version,
            "comfyui_mode": self.cfg.comfyui_mode,
            "comfyui_state": self.state,
            "comfyui_url": self.public_url(),
            "gpus": self.gpus,
            "node_types": self.node_types,
            "object_info_hash": self.object_info_hash,
        }
        result = await self.dispatcher.register(info)
        if self.run is not None:
            # 重新註冊時 Dispatcher 已把這台持有的 task 重新排隊
            self.run.request_cancel("not_owner")
        self._apply_control(result)
        if result.get("object_info_needed"):
            await self._upload_object_info()
        self.registered = True
        log.info("已向 Dispatcher 註冊：%s（%s）", self.cfg.name, self.dispatcher.worker_id)

    def _apply_control(self, r: dict[str, Any]) -> None:
        self.mode = r.get("mode", self.mode)
        self.desired = r.get("comfyui_desired", self.desired)
        self.target_launch_version = r.get("launch_version", self.target_launch_version)
        self.heartbeat_interval = float(r.get("heartbeat_interval_sec", self.heartbeat_interval))

    async def _heartbeat_loop(self) -> None:
        warned = False
        while True:
            try:
                if not self.registered:
                    await self._register()
                else:
                    r = await self.dispatcher.heartbeat(self._heartbeat_body())
                    self._apply_control(r)
                    for cmd in r.get("commands") or []:
                        await self._command(cmd)
                warned = False
            except DispatcherError as exc:
                if exc.status == 410:
                    log.warning("Dispatcher 要求重新註冊")
                    self.registered = False
                    continue
                log.error("Dispatcher 拒絕：%s", exc)
            except DispatcherUnavailable as exc:
                if not warned:
                    log.warning("連不上 Dispatcher（%s），持續重試", exc)
                    warned = True
            except Exception:
                log.exception("心跳失敗")
            await asyncio.sleep(self.heartbeat_interval)

    def _heartbeat_body(self) -> dict[str, Any]:
        applied = self.launch.version if (self.managed and self.launch) else (self.target_launch_version or 0)
        return {
            "comfyui_state": self.state,
            "gpus": self.gpus,
            "launch_version": applied,
            "launch_error": self.launch_error,
            "task": self.run.report() if self.run else None,
        }

    async def _command(self, cmd: dict[str, Any]) -> None:
        kind = cmd.get("type")
        log.info("收到指令：%s", cmd)
        if kind == "cancel":
            if self.run and self.run.task_id == cmd.get("task_id"):
                self.run.request_cancel("canceled" if cmd.get("reason") == "canceled" else "not_owner")
        elif kind == "stop_comfyui":
            if cmd.get("force") and self.run:
                self.run.request_cancel("preempted")
        elif kind == "restart_comfyui":
            self.restart_requested = True
            if cmd.get("force") and self.run:
                self.run.request_cancel("preempted")
        elif kind == "free_memory":
            await self.comfy.free()
        elif kind == "refresh_inventory":
            self.inventory_dirty = True
        elif kind == "apply_launch_config":
            self.failed_launch_version = None  # 管理者要求重試
            if cmd.get("now") and self.run:
                self.run.request_cancel("preempted")
        else:
            log.warning("不認得的指令：%s", cmd)

    # ================================================================ inventory

    async def _collect_inventory(self) -> None:
        info = await self.comfy.object_info()
        # 不排序：上游的 workflow 轉換照輸入的排列順序對應 widget 值，排序會把值放錯欄位
        raw = json.dumps(info, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.node_types = sorted(info.keys())
        self.object_info_hash = hashlib.sha256(raw).hexdigest()
        self._object_info_gz = gzip.compress(raw)
        try:
            stats = await self.comfy.system_stats()
            self.comfyui_version = str((stats.get("system") or {}).get("comfyui_version", ""))
            self.gpus = gpus_from_stats(stats)
        except (ComfyUnavailable, ComfyHTTPError):
            pass

    async def _upload_object_info(self) -> None:
        if self._object_info_gz:
            await self.dispatcher.put_object_info(self.object_info_hash, self._object_info_gz)

    async def _send_inventory(self) -> None:
        await self._collect_inventory()
        r = await self.dispatcher.inventory({
            "node_types": self.node_types,
            "object_info_hash": self.object_info_hash,
            "comfyui_version": self.comfyui_version,
            "comfyui_url": self.public_url(),
        })
        if r.get("object_info_needed"):
            await self._upload_object_info()
        self.inventory_dirty = False
        log.info("已回報 inventory：%d 個節點類別", len(self.node_types))

    # ================================================================ ComfyUI

    async def _supervise_loop(self) -> None:
        while True:
            try:
                async with self._lifecycle:
                    if self.managed:
                        await self._supervise_managed()
                    else:
                        await self._supervise_attach()
                    if self.state == "running" and self.inventory_dirty and self.registered:
                        await self._send_inventory()
            except (DispatcherUnavailable, DispatcherError, ComfyUnavailable, ComfyHTTPError) as exc:
                log.warning("監看 ComfyUI 時發生錯誤：%s", exc)
            except Exception:
                log.exception("監看 ComfyUI 失敗")
            await asyncio.sleep(SUPERVISE_SEC)

    async def _supervise_attach(self) -> None:
        alive = await self.comfy.alive()
        if alive and self.state != "running":
            self.inventory_dirty = True
        if not alive and self.state == "running" and self.run:
            log.warning("attach 的 ComfyUI 沒有回應")
        self.state = "running" if alive else "unreachable"
        if alive:
            await self._refresh_gpus()

    async def _refresh_gpus(self) -> None:
        try:
            self.gpus = gpus_from_stats(await self.comfy.system_stats())
        except (ComfyUnavailable, ComfyHTTPError):
            pass

    def _launch_pending(self) -> bool:
        return (
            self.managed
            and self.registered
            and self.target_launch_version is not None
            and (self.launch is None or self.launch.version != self.target_launch_version)
            and self.target_launch_version != self.failed_launch_version
        )

    async def _supervise_managed(self) -> None:
        busy = self.run is not None
        proc = self.proc

        if self.desired == "stopped":
            if proc.running and not busy:
                self.state = "stopping"
                await proc.stop()
            if not proc.running:
                self.state = "stopped"
            return

        if self._launch_pending() or self.restart_requested:
            if busy:
                return  # 等手上的 task 做完（領任務迴圈這段時間不再 lease）
            new = await self._fetch_launch() if self._launch_pending() else self.launch
            if new is None:
                return
            self.restart_requested = False
            await self._restart_with(new)
            return

        if not proc.running:
            if proc.exited_unexpectedly:
                log.error("ComfyUI 程序結束了，重新啟動")
                await proc.stop()
                if self.run:
                    self.run.request_cancel("comfy_crash")
            if time.monotonic() < self.next_start_at:
                return
            cfg = self.launch
            if cfg is None:
                cfg = await self._fetch_launch() if self.registered else None
                if cfg is None:
                    return  # 還沒有任何參數：等連上 Dispatcher
            await self._start(cfg)
            return

        if await self.comfy.alive():
            self.health_fails = 0
            self.state = "running"
            await self._refresh_gpus()
        else:
            self.health_fails += 1
            log.warning("ComfyUI 沒有回應（%d/%d）", self.health_fails, HEALTH_FAILS_TO_RESTART)
            if self.health_fails >= HEALTH_FAILS_TO_RESTART:
                self.health_fails = 0
                if self.run:
                    self.run.request_cancel("comfy_crash")
                self.state = "stopping"
                await proc.stop()
                self.state = "stopped"

    async def _fetch_launch(self) -> LaunchConfig | None:
        try:
            return LaunchConfig.from_dispatcher(await self.dispatcher.launch_config())
        except (DispatcherUnavailable, DispatcherError) as exc:
            log.warning("取得啟動參數失敗：%s", exc)
            return None

    async def _restart_with(self, new: LaunchConfig) -> None:
        log.info("套用啟動參數 v%s，重啟 ComfyUI", new.version)
        self.state = "stopping"
        await self.proc.stop()
        self.state = "stopped"
        await self._start(new)

    async def _start(self, cfg: LaunchConfig) -> None:
        self.comfy.set_url(f"http://127.0.0.1:{cfg.port}")
        self.state = "starting"
        try:
            # N24：Suite 看到這個變數就把管理功能交給 Dispatcher
            await self.proc.start(cfg.argv, {**cfg.env, "NUKOMFYMS_WORKER": self.cfg.name})
        except StartupError as exc:
            self.state = "stopped"
            tail = self.proc.log_tail()
            log.error("ComfyUI 啟動失敗（參數 v%s）：%s", cfg.version, exc)
            good = self.last_good
            if good is not None and good is not cfg and good.version != cfg.version:
                # 新參數不行：退回上一組能用的（§8.4）
                self.failed_launch_version = cfg.version
                self.launch_error = {"version": cfg.version, "message": str(exc), "log_tail": tail}
                log.warning("退回上一組能用的參數 v%s", good.version)
                await self._start(good)
                return
            self.launch_error = {"version": cfg.version, "message": str(exc), "log_tail": tail}
            self.launch = cfg  # 沒有可退的：之後照這組重試
            self.next_start_at = time.monotonic() + START_RETRY_SEC
            return
        self.state = "running"
        self.health_fails = 0
        self.inventory_dirty = True
        self.launch = cfg
        self.last_good = cfg
        if self.launch_error and self.launch_error.get("version") == cfg.version:
            self.launch_error = None
        if self.failed_launch_version is None:
            self.launch_error = None
        cfg.save(self.cfg.launch_cache)

    # ================================================================ 領任務

    def _can_lease(self) -> bool:
        return (
            self.registered
            and self.state == "running"
            and self.run is None
            and self.desired == "running"
            and self.mode == "active"
            and not self.restart_requested
            and not self._launch_pending()
            and not self.inventory_dirty
        )

    async def _work_loop(self) -> None:
        while True:
            if self._can_lease():
                try:
                    bundle = await self.dispatcher.lease()
                except DispatcherError as exc:
                    if exc.status == 410:
                        self.registered = False
                    else:
                        log.warning("lease 失敗：%s", exc)
                    bundle = None
                except DispatcherUnavailable:
                    bundle = None
                if bundle:
                    self.run = TaskRun(bundle)
                    self._run_task = asyncio.create_task(self._execute(self.run))
                    continue
            await asyncio.sleep(LEASE_IDLE_SEC)

    async def _execute(self, run: TaskRun) -> None:
        try:
            await run.run(self.comfy, self.dispatcher)
            if run.refresh_inventory:
                self.inventory_dirty = True  # 缺節點／模型：重新回報，Dispatcher 才不會再派過來
        finally:
            if self.run is run:
                self.run = None
