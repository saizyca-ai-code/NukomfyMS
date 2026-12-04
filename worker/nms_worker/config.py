"""設定檔 worker.yaml（docs/DESIGN.md §8.1）。

只放本機才知道的東西；ComfyUI 的啟動參數由 Dispatcher 管理（§8.4）。
相對路徑一律以設定檔所在的資料夾為準。環境變數可覆寫：
NMS_DISPATCHER_URL、NMS_WORKER_TOKEN、NMS_WORKER_NAME。
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

MODES = ("managed", "attach")


class ConfigError(Exception):
    pass


@dataclass
class Config:
    dispatcher_url: str
    worker_token: str
    name: str
    work_dir: Path
    comfyui_mode: str
    # managed
    python: Path | None = None
    main: Path | None = None
    cwd: Path | None = None
    startup_timeout_sec: float = 300
    # attach
    url: str | None = None
    # 合成師的 Nuke 連得到的 ComfyUI 位址；None = http://<hostname>:<port>
    public_url: str | None = None
    path: Path | None = None

    @property
    def log_dir(self) -> Path:
        return self.work_dir / "logs"

    @property
    def launch_cache(self) -> Path:
        return self.work_dir / "launch_config.json"


def _resolve(base: Path, value: Any) -> Path:
    p = Path(str(value))
    return p if p.is_absolute() else (base / p).resolve()


def load(path: str | os.PathLike, env: dict | None = None) -> Config:
    env = os.environ if env is None else env
    path = Path(path).resolve()
    if not path.is_file():
        raise ConfigError(f"找不到設定檔：{path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    base = path.parent
    comfy = data.get("comfyui") or {}

    dispatcher_url = env.get("NMS_DISPATCHER_URL") or data.get("dispatcher_url") or ""
    token = env.get("NMS_WORKER_TOKEN") or data.get("worker_token") or ""
    name = env.get("NMS_WORKER_NAME") or data.get("name") or socket.gethostname()
    if not dispatcher_url:
        raise ConfigError("缺少 dispatcher_url")
    if not token:
        raise ConfigError("缺少 worker_token（或環境變數 NMS_WORKER_TOKEN）")

    mode = comfy.get("mode", "managed")
    if mode not in MODES:
        raise ConfigError(f"comfyui.mode 只能是 {MODES}")
    cfg = Config(
        dispatcher_url=str(dispatcher_url).rstrip("/"),
        worker_token=str(token),
        name=str(name),
        work_dir=_resolve(base, data.get("work_dir", "./data")),
        comfyui_mode=mode,
        startup_timeout_sec=float(comfy.get("startup_timeout_sec", 300)),
        public_url=(str(comfy["public_url"]).rstrip("/") if comfy.get("public_url") else None),
        path=path,
    )
    if mode == "managed":
        if not comfy.get("python") or not comfy.get("main"):
            raise ConfigError("managed 模式需要 comfyui.python 與 comfyui.main")
        cfg.python = _resolve(base, comfy["python"])
        cfg.main = _resolve(base, comfy["main"])
        cfg.cwd = _resolve(base, comfy["cwd"]) if comfy.get("cwd") else cfg.main.parent
    else:
        if not comfy.get("url"):
            raise ConfigError("attach 模式需要 comfyui.url")
        cfg.url = str(comfy["url"]).rstrip("/")
    return cfg
