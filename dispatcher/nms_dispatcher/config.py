"""Dispatcher 設定。

讀取順序：預設值 → 設定檔（`dispatcher.toml`，或環境變數 NMS_DISPATCHER_CONFIG 指定的路徑）
→ 環境變數 `NMS_<欄位名稱大寫>`。

設定檔只存 hash：
- `worker_token_hash`：worker token 的 sha256（`nms-dispatcher new-worker-token` 產生）
- `admin_password_hash`：管理密碼的 scrypt hash（`nms-dispatcher hash-password` 產生）
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Settings:
    database_url: str = "sqlite:///./data/dispatcher.db"
    host: str = "0.0.0.0"
    port: int = 8700
    worker_token_hash: str = ""
    admin_password_hash: str = ""
    # 排程（§7.2）
    lease_sec: float = 60.0
    heartbeat_interval_sec: float = 5.0
    worker_offline_sec: float = 30.0
    reaper_interval_sec: float = 5.0
    max_attempts: int = 3
    exclude_after_failures: int = 2
    # 只派給這些作業系統的 Worker（N8：第一版全是 Windows）
    worker_os: list[str] = field(default_factory=lambda: ["windows"])

    @classmethod
    def load(cls, path: str | os.PathLike | None = None, env: dict | None = None) -> "Settings":
        env = os.environ if env is None else env
        s = cls()
        cfg_path = Path(path or env.get("NMS_DISPATCHER_CONFIG") or "dispatcher.toml")
        if cfg_path.is_file():
            data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
            for f in fields(cls):
                if f.name in data:
                    setattr(s, f.name, data[f.name])
        for f in fields(cls):
            raw = env.get(f"NMS_{f.name.upper()}")
            if raw is None:
                continue
            current = getattr(s, f.name)
            if isinstance(current, bool):
                value = raw.lower() in ("1", "true", "yes")
            elif isinstance(current, int):
                value = int(raw)
            elif isinstance(current, float):
                value = float(raw)
            elif isinstance(current, list):
                value = [x.strip() for x in raw.split(",") if x.strip()]
            else:
                value = raw
            setattr(s, f.name, value)
        return s
