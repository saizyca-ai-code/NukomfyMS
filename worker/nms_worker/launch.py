"""ComfyUI 啟動參數（docs/DESIGN.md §8.4）：Dispatcher 下發，本機留一份最後成功的。"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger("nms.launch")

# 就算 Dispatcher 給的參數沒有，也一定加上（§8.4）
FORCED_FLAGS = ("--listen", "--disable-auto-launch", "--disable-assets")


@dataclass
class LaunchConfig:
    version: int = 0
    argv: list[str] = field(default_factory=lambda: ["--port", "8188", *FORCED_FLAGS])
    env: dict[str, str] = field(default_factory=dict)
    port: int = 8188

    @classmethod
    def from_dispatcher(cls, data: dict) -> "LaunchConfig":
        argv = [str(a) for a in data.get("argv") or []]
        for flag in FORCED_FLAGS:
            if flag not in argv:
                argv.append(flag)
        return cls(
            version=int(data.get("version", 0)),
            argv=argv,
            env={str(k): str(v) for k, v in (data.get("env") or {}).items()},
            port=int(data.get("port", 8188)),
        )

    @classmethod
    def load(cls, path: Path) -> "LaunchConfig | None":
        try:
            return cls(**json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (ValueError, TypeError) as exc:
            log.warning("本機的啟動參數快取讀不出來，忽略：%s", exc)
            return None

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(json.dumps(asdict(self), ensure_ascii=False, indent=2).encode("utf-8"))
        tmp.replace(path)
