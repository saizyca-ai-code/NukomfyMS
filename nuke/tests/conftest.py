"""Nuke 端 Farm 邏輯的測試：不需要 Nuke，用真的 Dispatcher（背景 uvicorn）。

用 Dispatcher 的虛擬環境執行（裡面有 fastapi、uvicorn、pytest）：
    dispatcher/.venv/Scripts/python -m pytest nuke/tests
"""

import gzip
import hashlib
import json
import socket
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "nuke"))
sys.path.insert(0, str(ROOT / "dispatcher"))

# Nukomfy/__init__.py 會 import nuke；測試只用到不碰 Nuke API 的模組
_nuke = types.ModuleType("nuke")
_nuke.GUI = False
sys.modules.setdefault("nuke", _nuke)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FarmServer:
    def __init__(self, tmp_path):
        import uvicorn
        from fastapi.testclient import TestClient

        from nms_dispatcher.app import create_app
        from nms_dispatcher.config import Settings
        from nms_dispatcher.context import Context
        from nms_dispatcher.db import Database
        from nms_dispatcher.security import hash_password, new_worker_token

        self.token, digest = new_worker_token()
        self.admin_password = "admin-pass"
        settings = Settings(database_url=f"sqlite:///{tmp_path / 'farm.db'}", worker_token_hash=digest,
                            admin_password_hash=hash_password(self.admin_password))
        db = Database(settings.database_url)
        db.create_all()
        self.ctx = Context(settings=settings, db=db)
        app = create_app(ctx=self.ctx, run_reaper=False)
        self.client = TestClient(app)
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        cfg = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)

    # 模擬一台 Worker（直接打 Worker API）
    def worker(self, name="render-01", nodes=("KSampler", "SaveImage", "NukomfyRead")):
        oi = {n: {"input": {"required": {}}} for n in nodes}
        raw = json.dumps(oi).encode()
        h = hashlib.sha256(raw).hexdigest()
        headers = {"Authorization": f"Bearer {self.token}"}
        r = self.client.post("/worker/v1/register", headers=headers, json={
            "name": name, "os": "win32", "comfyui_state": "running",
            "comfyui_url": f"http://{name}:8188", "node_types": list(nodes), "object_info_hash": h})
        assert r.status_code == 200, r.text
        wid = r.json()["worker_id"]
        headers["X-NMS-Worker-Id"] = wid
        if r.json()["object_info_needed"]:
            self.client.put(f"/worker/v1/object_info/{h}", content=gzip.compress(raw), headers=headers)
        return headers

    def lease(self, headers):
        r = self.client.post("/worker/v1/lease", headers=headers)
        return r.json() if r.status_code == 200 else None

    def finish(self, headers, task_id, ok=True):
        self.client.post(f"/worker/v1/tasks/{task_id}/started", headers=headers, json={})
        if ok:
            r = self.client.post(f"/worker/v1/tasks/{task_id}/complete", headers=headers, json={})
        else:
            r = self.client.post(f"/worker/v1/tasks/{task_id}/fail", headers=headers,
                                 json={"error_code": "invalid_input", "message": "bad input"})
        assert r.status_code == 200, r.text


@pytest.fixture
def farm(tmp_path):
    s = FarmServer(tmp_path)
    yield s
    s.stop()


@pytest.fixture
def farm_settings(farm, monkeypatch):
    """Nukomfy 設定指向測試 Dispatcher（不讀寫使用者的設定檔）。"""
    from Nukomfy.core.settings import settings
    monkeypatch.setattr(type(settings), "farm_dispatcher_url", farm.base, raising=False)
    return settings


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    """本機送出紀錄改用暫存 SQLite。"""
    from Nukomfy.data import db
    monkeypatch.setattr(db, "_DB_FILE", str(tmp_path / "history.db"))
    monkeypatch.setattr(db, "_DIR", str(tmp_path))
    monkeypatch.setattr(db, "_conn", None)
    yield db
    if db._conn is not None:
        db._conn.close()
