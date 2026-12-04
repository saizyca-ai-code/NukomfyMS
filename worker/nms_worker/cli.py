"""指令列：

    run_worker.py run   -c worker.yaml     啟動 Worker
    run_worker.py check -c worker.yaml     檢查設定、Dispatcher 與 ComfyUI 連線（不註冊）
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import logging.handlers
import signal
import sys

import aiohttp

from . import __version__
from .config import Config, ConfigError, load


def _setup_logging(cfg: Config) -> None:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    fileh = logging.handlers.RotatingFileHandler(
        cfg.log_dir / "worker.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fileh.setFormatter(fmt)
    root.handlers[:] = [console, fileh]


async def _run(cfg: Config) -> None:
    from .agent import Agent

    agent = Agent(cfg)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, agent.stop)
        except (NotImplementedError, RuntimeError):
            pass  # Windows：靠 KeyboardInterrupt
    logging.getLogger("nms").info("NukomfyMS Worker %s 啟動：%s → %s", __version__, cfg.name, cfg.dispatcher_url)
    try:
        await agent.run_forever()
    except asyncio.CancelledError:
        agent.stop()
        raise


async def _check(cfg: Config) -> int:
    ok = True
    print(f"名稱：{cfg.name}\nDispatcher：{cfg.dispatcher_url}\nComfyUI 模式：{cfg.comfyui_mode}")
    if cfg.comfyui_mode == "managed":
        for label, p in (("Python", cfg.python), ("main.py", cfg.main)):
            exists = p.exists()
            ok &= exists
            print(f"{label}：{p} {'OK' if exists else '找不到'}")
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=10)) as s:
        try:
            async with s.get(cfg.dispatcher_url + "/api/v1/ping") as r:
                print(f"Dispatcher：HTTP {r.status} {await r.text()}")
                ok &= r.status == 200
        except Exception as exc:
            print(f"Dispatcher：連不上（{exc}）")
            ok = False
        if cfg.comfyui_mode == "attach":
            try:
                async with s.get(cfg.url + "/system_stats") as r:
                    print(f"ComfyUI：HTTP {r.status}")
                    ok &= r.status == 200
            except Exception as exc:
                print(f"ComfyUI：連不上（{exc}）")
                ok = False
    print("檢查通過" if ok else "檢查沒有通過")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="nms-worker")
    parser.add_argument("cmd", choices=["run", "check"])
    parser.add_argument("-c", "--config", default="worker.yaml")
    args = parser.parse_args(argv)
    try:
        cfg = load(args.config)
    except ConfigError as exc:
        print(f"設定錯誤：{exc}", file=sys.stderr)
        sys.exit(2)
    if args.cmd == "check":
        sys.exit(asyncio.run(_check(cfg)))
    _setup_logging(cfg)
    try:
        asyncio.run(_run(cfg))
    except KeyboardInterrupt:
        pass
