"""各 API 共用的狀態：設定、資料庫、時鐘、object_info 快取。"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import Request
from sqlalchemy import select

from .config import Settings
from .db import Database, utcnow
from .models import ObjectInfoBlob, Worker
from .security import RateLimiter


@dataclass
class Context:
    settings: Settings
    db: Database
    clock: Callable[[], datetime] = utcnow
    admin_limiter: RateLimiter = field(default_factory=RateLimiter)
    _object_info_cache: tuple[tuple, dict] | None = None

    def now(self) -> datetime:
        return self.clock()

    def merged_object_info(self) -> dict[str, Any]:
        """所有 online Worker 的 object_info 合併（§7.4）：最近註冊的一份為底，再補上其他台才有的節點。"""
        with self.db.read() as s:
            rows = s.execute(
                select(Worker.object_info_hash)
                .where(Worker.status == "online", Worker.object_info_hash != "")
                .order_by(Worker.registered_at.desc())
            ).all()
            hashes = tuple(dict.fromkeys(h for (h,) in rows))
            if self._object_info_cache and self._object_info_cache[0] == hashes:
                return self._object_info_cache[1]
            merged: dict[str, Any] = {}
            complete = True
            for h in hashes:
                blob = s.get(ObjectInfoBlob, h)
                if blob is None:
                    # inventory 先到、blob 還在上傳：這次不快取，否則同一組 hash 會一直回傳不完整的結果
                    complete = False
                    continue
                for k, v in json.loads(gzip.decompress(blob.content)).items():
                    if k not in merged:
                        merged[k] = ordered_inputs(v)
        if complete:
            self._object_info_cache = (hashes, merged)
        return merged


def ordered_inputs(info: Any) -> Any:
    """把節點的 `input` 各區段照 `input_order` 重排。

    上游 Nuke 的 workflow 轉換照 `input.required`／`optional` 的排列順序對應 widget 值；
    舊版 Worker 上傳時把 key 排成字母順序，值會放錯欄位。`input_order` 沒列到的放最後。
    """
    if not isinstance(info, dict):
        return info
    inputs, order = info.get("input"), info.get("input_order")
    if not isinstance(inputs, dict) or not isinstance(order, dict):
        return info
    fixed = dict(inputs)
    for section, names in order.items():
        spec = inputs.get(section)
        if not isinstance(spec, dict) or not isinstance(names, list):
            continue
        rank = {n: i for i, n in enumerate(names)}
        fixed[section] = dict(sorted(spec.items(), key=lambda kv: rank.get(kv[0], len(rank))))
    return {**info, "input": fixed}


def get_ctx(request: Request) -> Context:
    return request.app.state.ctx


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="microseconds") + "Z" if dt else None


def parse_iso(value: str) -> datetime:
    v = value.strip()
    if v.endswith("Z"):
        v = v[:-1]
    dt = datetime.fromisoformat(v)
    return dt if dt.tzinfo is None else dt.astimezone(timezone.utc).replace(tzinfo=None)
