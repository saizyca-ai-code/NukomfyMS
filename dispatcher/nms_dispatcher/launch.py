"""ComfyUI 啟動參數：共用預設＋單台覆寫（docs/DESIGN.md §8.4、N15）。

args 以選項為 key：值 true = 不帶值的旗標；字串／數字 = 帶值；單台覆寫設 null = 拿掉共用預設的那一項。
env 合併規則相同。只能改參數與環境變數，執行檔位置在 Worker 本機設定。
"""

from __future__ import annotations

from typing import Any

# Worker 一律加上、不能拿掉的參數
FORCED_FLAGS = ("--listen", "--disable-auto-launch", "--disable-assets")
DEFAULT_PORT = "8188"


class LaunchConfigError(ValueError):
    pass


def validate(args: dict[str, Any], env: dict[str, Any]) -> None:
    for key, value in args.items():
        if not isinstance(key, str) or not key.startswith("--") or len(key) < 3 or any(c.isspace() for c in key):
            raise LaunchConfigError(f"參數名稱必須以 -- 開頭且不含空白：{key!r}")
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise LaunchConfigError(f"參數 {key} 的值只能是字串、數字、true 或 null")
        if value is False:
            raise LaunchConfigError(f"參數 {key}：要拿掉請用 null")
    for key, value in env.items():
        if not isinstance(key, str) or not key or "=" in key:
            raise LaunchConfigError(f"環境變數名稱不合法：{key!r}")
        if value is not None and not isinstance(value, str):
            raise LaunchConfigError(f"環境變數 {key} 的值必須是字串或 null")


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in base.items() if v is not None}
    for k, v in override.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


def effective(default: dict, override: dict) -> dict[str, Any]:
    """合併結果：{args, env, argv, port}。argv 是 `main.py` 之後的完整參數。"""
    args = _merge(default.get("args") or {}, override.get("args") or {})
    env = _merge(default.get("env") or {}, override.get("env") or {})
    args.setdefault("--port", DEFAULT_PORT)
    for flag in FORCED_FLAGS:
        args[flag] = True
    argv: list[str] = []
    for key, value in args.items():
        if value is True:
            argv.append(key)
        else:
            argv += [key, str(value)]
    return {"args": args, "env": {k: str(v) for k, v in env.items()}, "argv": argv, "port": int(args["--port"])}
