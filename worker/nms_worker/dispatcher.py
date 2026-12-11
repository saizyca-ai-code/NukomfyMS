"""呼叫 Dispatcher 的 Worker API（docs/DESIGN.md §8.2），不走系統 proxy。"""

from __future__ import annotations

import json
from typing import Any

import aiohttp


class DispatcherUnavailable(Exception):
    pass


class DispatcherError(Exception):
    def __init__(self, status: int, body: Any):
        super().__init__(f"Dispatcher 回應 HTTP {status}：{str(body)[:300]}")
        self.status = status
        self.body = body


class DispatcherClient:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/") + "/worker/v1"
        self.token = token
        self.worker_id: str | None = None
        self._session: aiohttp.ClientSession | None = None

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=60, sock_connect=10)
            # 閒置連線保留時間要比伺服器短（uvicorn 預設 5 秒），否則會拿到剛被關掉的連線
            connector = aiohttp.TCPConnector(keepalive_timeout=2)
            self._session = aiohttp.ClientSession(timeout=timeout, trust_env=False, connector=connector)
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    def _headers(self) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.token}"}
        if self.worker_id:
            h["X-NMS-Worker-Id"] = self.worker_id
        return h

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        for attempt in range(2):
            try:
                async with self.session.request(method, self.url + path, headers=self._headers(), **kwargs) as resp:
                    text = await resp.text()
                    status = resp.status
                break
            except aiohttp.ServerDisconnectedError as exc:
                # 重用的連線剛好被伺服器關掉：請求沒有送達，重送一次
                if attempt == 0:
                    continue
                raise DispatcherUnavailable(f"{type(exc).__name__}: {exc}") from exc
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                raise DispatcherUnavailable(f"{type(exc).__name__}: {exc}") from exc
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = text
        if status >= 400:
            raise DispatcherError(status, body)
        return body

    async def register(self, info: dict[str, Any]) -> dict[str, Any]:
        result = await self._request("POST", "/register", json=info)
        self.worker_id = result["worker_id"]
        return result

    async def put_object_info(self, digest: str, gz: bytes) -> None:
        await self._request("PUT", f"/object_info/{digest}", data=gz)

    async def inventory(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/inventory", json=body)

    async def heartbeat(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/heartbeat", json=body)

    async def lease(self) -> dict[str, Any] | None:
        return await self._request("POST", "/lease")

    async def started(self, task_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/tasks/{task_id}/started")

    async def complete(self, task_id: str) -> None:
        await self._request("POST", f"/tasks/{task_id}/complete")

    async def fail(self, task_id: str, code: str, message: str, detail: str = "") -> None:
        await self._request("POST", f"/tasks/{task_id}/fail", json={"error_code": code, "message": message, "detail": detail})

    async def launch_config(self) -> dict[str, Any]:
        return await self._request("GET", "/launch_config")
