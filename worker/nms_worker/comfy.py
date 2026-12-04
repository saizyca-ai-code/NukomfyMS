"""呼叫 ComfyUI 的 HTTP 與 WebSocket API（只用 aiohttp，不走系統 proxy）。

結構參考 ComfyFarm Worker；不上傳下載檔案（N5：輸入輸出都在共享磁碟）。
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import aiohttp

log = logging.getLogger("nms.comfy")


class ComfyUnavailable(Exception):
    """連不上 ComfyUI（程序結束、當掉或網路問題）。"""


class ComfyHTTPError(Exception):
    def __init__(self, status: int, body: Any):
        super().__init__(f"ComfyUI 回應 HTTP {status}：{str(body)[:500]}")
        self.status = status
        self.body = body


class WebSocketClosed(Exception):
    pass


class ComfyClient:
    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None

    def set_url(self, url: str) -> None:
        self.url = url.rstrip("/")

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=120)
            self._session = aiohttp.ClientSession(timeout=timeout, trust_env=False)
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            async with self.session.request(method, self.url + path, **kwargs) as resp:
                text = await resp.text()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise ComfyUnavailable(f"{type(exc).__name__}: {exc}") from exc
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = text
        if status >= 400:
            raise ComfyHTTPError(status, body)
        return body

    async def system_stats(self) -> dict[str, Any]:
        return await self._request("GET", "/system_stats")

    async def alive(self) -> bool:
        try:
            await self._request("GET", "/system_stats", timeout=aiohttp.ClientTimeout(total=10))
        except (ComfyUnavailable, ComfyHTTPError):
            return False
        return True

    async def object_info(self) -> dict[str, Any]:
        return await self._request("GET", "/object_info", timeout=aiohttp.ClientTimeout(total=300))

    async def queue_prompt(self, prompt: dict, prompt_id: str, extra_data: dict, client_id: str) -> None:
        await self._request(
            "POST",
            "/prompt",
            json={"prompt": prompt, "prompt_id": prompt_id, "extra_data": extra_data, "client_id": client_id},
        )

    async def interrupt(self, prompt_id: str) -> None:
        """停止這個 prompt：還在排隊就移除，正在執行就中斷。"""
        try:
            await self._request("POST", "/queue", json={"delete": [prompt_id]})
            await self._request("POST", "/interrupt", json={"prompt_id": prompt_id})
        except (ComfyUnavailable, ComfyHTTPError) as exc:
            log.warning("中斷 prompt %s 失敗：%s", prompt_id, exc)

    async def free(self) -> None:
        try:
            await self._request("POST", "/free", json={"unload_models": True, "free_memory": True})
        except (ComfyUnavailable, ComfyHTTPError) as exc:
            log.warning("釋放顯示卡記憶體失敗：%s", exc)

    async def history(self, prompt_id: str) -> dict[str, Any] | None:
        data = await self._request("GET", f"/history/{prompt_id}") or {}
        return data.get(prompt_id)

    async def queue_state(self) -> dict[str, Any]:
        return await self._request("GET", "/queue")

    @asynccontextmanager
    async def connect_ws(self, client_id: str):
        ws_url = "ws" + self.url[len("http"):] + "/ws"
        try:
            ws = await self.session.ws_connect(ws_url, params={"clientId": client_id}, max_msg_size=0, heartbeat=30)
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise WebSocketClosed(f"無法連上 ComfyUI WebSocket：{exc}") from exc
        try:
            yield ws
        finally:
            await ws.close()


async def receive_json(ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any] | None:
    """下一則 JSON 訊息；二進位（預覽圖）回傳 None；斷線丟 WebSocketClosed。"""
    msg = await ws.receive()
    if msg.type == aiohttp.WSMsgType.TEXT:
        try:
            return json.loads(msg.data)
        except ValueError:
            return None
    if msg.type == aiohttp.WSMsgType.BINARY:
        return None
    raise WebSocketClosed(f"WebSocket 中斷（{msg.type.name}）")


def gpus_from_stats(stats: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for i, d in enumerate(stats.get("devices") or []):
        if d.get("type") == "cpu":
            continue
        out.append({
            "index": d.get("index", i),
            "name": d.get("name", ""),
            "vram_total_mb": int((d.get("vram_total") or 0) / 1048576),
            "vram_free_mb": int((d.get("vram_free") or 0) / 1048576),
        })
    return out
