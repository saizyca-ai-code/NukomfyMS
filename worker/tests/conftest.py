"""整合測試：真的 Dispatcher（子程序）＋ 真的 Worker（子程序）＋ 假 ComfyUI（tests/fake_comfy.py）。

Dispatcher 用 ../dispatcher/.venv 的 Python（先在 dispatcher/ 執行 `uv sync`）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WORKER_DIR = HERE.parent
REPO = WORKER_DIR.parent
DISPATCHER_PY = REPO / "dispatcher" / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
ADMIN_PASSWORD = "test-admin"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def scrypt_hash(pw: str) -> str:
    salt = secrets.token_bytes(16)
    d = hashlib.scrypt(pw.encode(), salt=salt, n=2**15, r=8, p=1, dklen=32, maxmem=128 * 1024 * 1024)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(d).decode()}"


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        pass


class Dispatcher:
    def __init__(self, tmp: Path):
        if not DISPATCHER_PY.exists():
            pytest.skip("先在 dispatcher/ 執行 uv sync")
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.token = "nms_wrk_" + secrets.token_urlsafe(16)
        db = (tmp / "dispatcher.db").as_posix()
        toml = tmp / "dispatcher.toml"
        toml.write_text(
            f'database_url = "sqlite:///{db}"\nhost = "127.0.0.1"\nport = {self.port}\n'
            f'worker_token_hash = "{hashlib.sha256(self.token.encode()).hexdigest()}"\n'
            f'admin_password_hash = "{scrypt_hash(ADMIN_PASSWORD)}"\n'
            "lease_sec = 6\nheartbeat_interval_sec = 1\nworker_offline_sec = 5\nreaper_interval_sec = 1\n",
            encoding="utf-8",
        )
        self.log = open(tmp / "dispatcher.log", "wb")
        self.proc = subprocess.Popen(
            [str(DISPATCHER_PY), "-m", "nms_dispatcher", "serve", "-c", str(toml)],
            cwd=str(REPO / "dispatcher"), stdout=self.log, stderr=subprocess.STDOUT,
        )
        wait_for(lambda: self.get("/api/v1/ping"), 30, "Dispatcher 沒有啟動")

    def request(self, method: str, path: str, body=None, admin=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if admin:
            req.add_header("X-NMS-Admin-Password", ADMIN_PASSWORD)
        try:
            with _opener.open(req, timeout=10) as r:
                text = r.read().decode()
                return json.loads(text) if text else None
        except urllib.error.URLError:
            return None

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None, admin=False):
        return self.request("POST", path, body or {}, admin)

    def put(self, path, body, admin=True):
        return self.request("PUT", path, body, admin)

    def submit(self, job_id: str, nodes_list: list[dict], **extra):
        tasks = [{"prompt_id": f"{job_id}-p{i}", "prompt": nodes, "extra_data": {"nfy_job_id": job_id}}
                 for i, nodes in enumerate(nodes_list)]
        return self.post("/api/v1/jobs", {"nfy_job_id": job_id, "submitted_by": "test", "tasks": tasks, **extra})

    def job(self, job_id):
        return self.get(f"/api/v1/jobs/{job_id}")

    def task(self, task_id):
        return self.get(f"/api/v1/tasks/{task_id}")

    def workers(self):
        return (self.get("/api/v1/workers") or {}).get("workers", [])

    def worker(self, name):
        return next((w for w in self.workers() if w["name"] == name), None)

    def close(self):
        kill_tree(self.proc)
        self.log.close()


class WorkerProc:
    def __init__(self, tmp: Path, d: Dispatcher, name: str):
        self.dir = tmp / name
        self.dir.mkdir()
        self.name = name
        (self.dir / "worker.yaml").write_text(
            f"dispatcher_url: {d.url}\nworker_token: {d.token}\nname: {name}\nwork_dir: ./data\n"
            f"comfyui:\n  mode: managed\n  python: {Path(sys.executable).as_posix()}\n"
            f"  main: {(HERE / 'fake_comfy.py').as_posix()}\n  startup_timeout_sec: 20\n",
            encoding="utf-8",
        )
        self.start()

    def start(self):
        self.log = open(self.dir / "stdout.log", "ab")
        env = {**os.environ, "PYTHONUTF8": "1"}
        self.proc = subprocess.Popen(
            [sys.executable, "-s", str(WORKER_DIR / "run_worker.py"), "run", "-c", "worker.yaml"],
            cwd=str(self.dir), stdout=self.log, stderr=subprocess.STDOUT, env=env,
        )

    def kill(self):
        kill_tree(self.proc)
        self.log.close()

    def logs(self) -> str:
        p = self.dir / "data" / "logs" / "worker.log"
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def wait_for(fn, timeout: float, message: str, interval: float = 0.3):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"{message}（最後的值：{last!r}）")


@pytest.fixture
def farm(tmp_path):
    d = Dispatcher(tmp_path)
    workers: list[WorkerProc] = []

    class Farm:
        dispatcher = d

        def add_worker(self, name="w1"):
            w = WorkerProc(tmp_path, d, name)
            workers.append(w)
            return w

        def set_port(self, worker_name, port):
            wid = d.worker(worker_name)["id"]
            d.put(f"/api/v1/admin/workers/{wid}/launch_config", {"args": {"--port": str(port)}})

    f = Farm()
    # 每台的 port 由 Dispatcher 的啟動參數決定（§8.4），先設好共用預設
    d.put("/api/v1/admin/launch_config/default", {"args": {"--port": str(free_port())}})
    try:
        yield f
    finally:
        for w in workers:
            w.kill()
        d.close()
        for w in workers:
            log = w.logs()
            if log:
                print(f"\n----- {w.name} worker.log -----\n{log[-4000:]}")
