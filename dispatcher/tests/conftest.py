from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from nms_dispatcher.app import create_app, reap_once
from nms_dispatcher.config import Settings
from nms_dispatcher.context import Context
from nms_dispatcher.db import Database
from nms_dispatcher.security import hash_password, new_worker_token

ADMIN_PASSWORD = "test-admin"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 1, 0, 0, 0)

    def __call__(self):
        return self.t

    def advance(self, seconds: float):
        self.t += timedelta(seconds=seconds)


class Harness:
    def __init__(self, tmp_path):
        token, digest = new_worker_token()
        self.token = token
        self.settings = Settings(
            database_url=f"sqlite:///{tmp_path / 'test.db'}",
            worker_token_hash=digest,
            admin_password_hash=hash_password(ADMIN_PASSWORD),
        )
        self.clock = Clock()
        db = Database(self.settings.database_url)
        db.create_all()
        self.ctx = Context(settings=self.settings, db=db, clock=self.clock)
        self.client = TestClient(create_app(ctx=self.ctx, run_reaper=False))

    # -------------------------------------------------- 工具

    def reap(self):
        return reap_once(self.ctx)

    def admin(self, method: str, path: str, **kw):
        headers = {"X-NMS-Admin-Password": ADMIN_PASSWORD}
        return self.client.request(method, "/api/v1/admin" + path, headers=headers, **kw)

    def worker(self, name="render-01", nodes=("KSampler", "SaveImage"), object_info=None, **extra):
        return FakeWorker(self, name, list(nodes), object_info, extra)

    def submit(self, nfy_job_id="job-1", n_tasks=1, nodes=("KSampler", "SaveImage"), **extra):
        tasks = []
        for i in range(n_tasks):
            prompt = {str(k): {"class_type": c, "inputs": {}} for k, c in enumerate(nodes)}
            tasks.append({"prompt_id": f"{nfy_job_id}-p{i}", "prompt": prompt, "extra_data": {"nfy_job_id": nfy_job_id},
                          "frame_first": i * 10 + 1, "frame_last": i * 10 + 10})
        body = {"nfy_job_id": nfy_job_id, "name": "test", "submitted_by": "artist", "tasks": tasks, **extra}
        return self.client.post("/api/v1/jobs", json=body)


class FakeWorker:
    def __init__(self, h: Harness, name, nodes, object_info, extra):
        self.h = h
        self.name = name
        self.nodes = nodes
        self.object_info = object_info or {n: {"input": {}} for n in nodes}
        raw = json.dumps(self.object_info).encode()
        self.oi_hash = hashlib.sha256(raw).hexdigest()
        self.oi_gz = gzip.compress(raw)
        self.extra = extra
        self.id = None

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.h.token}", "X-NMS-Worker-Id": self.id or ""}

    def register(self):
        body = {"name": self.name, "os": "win32", "comfyui_state": "running", "comfyui_url": f"http://{self.name}:8188",
                "node_types": self.nodes, "object_info_hash": self.oi_hash, **self.extra}
        r = self.h.client.post("/worker/v1/register", json=body, headers=self.headers)
        assert r.status_code == 200, r.text
        self.id = r.json()["worker_id"]
        if r.json()["object_info_needed"]:
            r2 = self.h.client.put(f"/worker/v1/object_info/{self.oi_hash}", content=self.oi_gz, headers=self.headers)
            assert r2.status_code == 200, r2.text
        return r.json()

    def heartbeat(self, task=None, **kw):
        body = {"comfyui_state": "running", "task": task, **kw}
        r = self.h.client.post("/worker/v1/heartbeat", json=body, headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()

    def lease(self):
        r = self.h.client.post("/worker/v1/lease", headers=self.headers)
        assert r.status_code in (200, 204), r.text
        return r.json() if r.status_code == 200 else None

    def post(self, path, **kw):
        return self.h.client.post("/worker/v1" + path, headers=self.headers, **kw)


@pytest.fixture
def h(tmp_path):
    harness = Harness(tmp_path)
    with harness.client:
        yield harness
    harness.ctx.db.dispose()
