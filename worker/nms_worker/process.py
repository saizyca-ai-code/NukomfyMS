"""managed 模式：由 Worker 啟動、監看、停止 ComfyUI（結構參考 ComfyFarm Worker）。

ComfyUI 的輸出寫到 work_dir/logs/comfyui.log。停止時連同子程序一起結束。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .comfy import ComfyClient

log = logging.getLogger("nms.process")

# 新參數啟動失敗時回報給 Dispatcher 的 log 行數
LOG_TAIL_LINES = 30


class StartupError(Exception):
    pass


class ManagedComfy:
    def __init__(self, python: Path, main: Path, cwd: Path, log_dir: Path, comfy: ComfyClient, startup_timeout: float):
        self.python, self.main, self.cwd = python, main, cwd
        self.log_path = log_dir / "comfyui.log"
        self.comfy = comfy
        self.startup_timeout = startup_timeout
        self.proc: asyncio.subprocess.Process | None = None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    @property
    def exited_unexpectedly(self) -> bool:
        return self.proc is not None and self.proc.returncode is not None

    def command(self, argv: list[str]) -> list[str]:
        return [str(self.python), "-s", str(self.main), *argv]

    async def start(self, argv: list[str], env: dict[str, str]) -> None:
        if await self.comfy.alive():
            raise StartupError(f"{self.comfy.url} 已經有別的 ComfyUI 在執行（同一個 port 只能有一個）")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = self.command(argv)
        with self.log_path.open("ab") as logfile:
            logfile.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 啟動：{' '.join(cmd)} =====\n".encode())
            logfile.flush()
            kwargs: dict = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            log.info("啟動 ComfyUI：%s", " ".join(cmd))
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=str(self.cwd),
                    env={**os.environ, **env},
                    stdin=subprocess.DEVNULL,
                    stdout=logfile,
                    stderr=subprocess.STDOUT,
                    **kwargs,
                )
            except OSError as exc:
                raise StartupError(f"無法啟動 ComfyUI：{exc}") from exc
        await self._wait_ready()

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.returncode is not None:
                raise StartupError(f"ComfyUI 啟動失敗（結束代碼 {self.proc.returncode}）")
            if await self.comfy.alive():
                log.info("ComfyUI 已就緒（%s）", self.comfy.url)
                return
            await asyncio.sleep(1)
        await self.stop()
        raise StartupError(f"ComfyUI 在 {self.startup_timeout:.0f} 秒內沒有回應")

    async def stop(self) -> None:
        proc = self.proc
        if proc is None:
            return
        if proc.returncode is None:
            log.info("停止 ComfyUI（pid %s）", proc.pid)
            if sys.platform == "win32":
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/T", "/F", "/PID", str(proc.pid),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )  # fmt: skip
                await killer.wait()
            else:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), 30)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        self.proc = None

    def log_tail(self, lines: int = LOG_TAIL_LINES) -> str:
        try:
            data = self.log_path.read_bytes()[-20000:]
        except OSError:
            return ""
        return "\n".join(data.decode("utf-8", "replace").splitlines()[-lines:])
