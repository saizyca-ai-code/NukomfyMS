"""資料庫連線（N7：SQLAlchemy 2 + SQLite）。

Dispatcher 只有一個程序，寫入一律經過 `Database.write()`：用一把程序內的鎖把寫入交易排成一列，
等同 SQLite 的 `BEGIN IMMEDIATE`，lease 不會兩台拿到同一個 task。讀取不需要鎖（WAL 模式）。
日後換 PostgreSQL 時，lease 改用 `FOR UPDATE SKIP LOCKED`，鎖可以拿掉。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .models import Base


def utcnow() -> datetime:
    """目前時間（UTC、不帶時區，SQLite 直接存）。測試時可以替換。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Database:
    def __init__(self, url: str):
        self.url = url
        connect_args = {}
        if url.startswith("sqlite"):
            path = url.split("///", 1)[-1]
            if path and path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            connect_args = {"check_same_thread": False, "timeout": 30}
        self.engine = create_engine(url, connect_args=connect_args)
        if url.startswith("sqlite"):
            event.listen(self.engine, "connect", _sqlite_pragmas)
        self._session = sessionmaker(self.engine, expire_on_commit=False)
        self._lock = threading.RLock()

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def read(self) -> Iterator[Session]:
        with self._session() as s:
            yield s

    @contextmanager
    def write(self) -> Iterator[Session]:
        with self._lock, self._session() as s, s.begin():
            yield s

    def dispose(self) -> None:
        self.engine.dispose()


def _sqlite_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()
