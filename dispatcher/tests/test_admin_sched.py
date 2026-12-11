"""管理 API、pool 與優先權排序、啟動參數。"""


def test_admin_password(h):
    assert h.client.get("/api/v1/admin/check").status_code == 401
    assert h.admin("GET", "/check").status_code == 200


def test_admin_rate_limit(h):
    for _ in range(10):
        h.client.get("/api/v1/admin/check", headers={"X-NMS-Admin-Password": "wrong"})
    assert h.admin("GET", "/check").status_code == 429


def test_priority_order(h):
    w = h.worker()
    w.register()
    h.submit("low", priority=10)
    h.clock.advance(1)
    h.submit("high", priority=90)
    h.clock.advance(1)
    h.submit("mid", priority=50)
    order = []
    for _ in range(3):
        got = w.lease()
        order.append(got["prompt_id"].split("-")[0])
        w.post(f"/tasks/{got['task_id']}/complete")
    assert order == ["high", "mid", "low"]


def test_set_priority_no_auth(h):
    w = h.worker()
    w.register()
    a = h.submit("a").json()
    h.clock.advance(1)
    h.submit("b")
    r = h.client.post(f"/api/v1/jobs/{a['id']}/priority", json={"priority": 0})
    assert r.status_code == 200 and r.json()["tasks"][0]["priority"] == 0
    assert w.lease()["prompt_id"].startswith("b")


def test_pool_preference(h):
    """N12：先做自己 pool 的工作，閒著也做沒指定 pool 的；不屬於該 pool 的 Worker 不做。"""
    pool = h.admin("POST", "/pools", json={"name": "fx"}).json()
    inpool, outpool = h.worker("in"), h.worker("out")
    inpool.register()
    outpool.register()
    h.admin("PUT", f"/workers/{inpool.id}/pools", json={"pool_ids": [pool["id"]]})

    h.submit("open", priority=90)
    h.clock.advance(1)
    h.submit("fx", pool_ids=[pool["id"]], priority=10)

    assert inpool.lease()["prompt_id"].startswith("fx")  # pool 順序勝過優先權
    assert outpool.lease()["prompt_id"].startswith("open")

    h.submit("fx2", pool_ids=[pool["id"]])
    assert outpool.lease() is None  # out 不屬於 fx（而且手上還有一個）


def test_pool_unknown_rejected(h):
    assert h.submit(pool_ids=["nope"]).status_code == 422


def test_worker_mode_and_comfyui_desired(h):
    w = h.worker()
    w.register()
    h.submit()
    h.admin("POST", f"/workers/{w.id}/mode", json={"mode": "draining"})
    assert w.lease() is None
    h.admin("POST", f"/workers/{w.id}/mode", json={"mode": "active"})
    r = h.admin("POST", f"/workers/{w.id}/comfyui", json={"action": "stop"})
    assert r.json()["comfyui_desired"] == "stopped"
    hb = w.heartbeat()
    assert hb["comfyui_desired"] == "stopped"
    assert {"type": "stop_comfyui", "force": False} in hb["commands"]
    assert w.heartbeat()["commands"] == []  # 指令只送一次
    assert w.lease() is None
    h.admin("POST", f"/workers/{w.id}/comfyui", json={"action": "start"})
    assert w.lease() is not None


def test_attach_cannot_restart(h):
    w = h.worker(comfyui_mode="attach")
    w.register()
    assert h.admin("POST", f"/workers/{w.id}/comfyui", json={"action": "restart"}).status_code == 409
    assert h.admin("POST", f"/workers/{w.id}/comfyui", json={"action": "free"}).status_code == 200


def test_os_filter(h):
    w = h.worker(os="linux")
    w.register()
    h.submit()
    assert w.lease() is None


def test_launch_config(h):
    a, b = h.worker("a"), h.worker("b")
    a.register()
    b.register()
    v0 = a.heartbeat()["launch_version"]
    r = h.admin("PUT", "/launch_config/default", json={
        "args": {"--output-directory": r"\\server\share\out", "--disable-xformers": True, "--port": 8199},
        "env": {"PYTHONUTF8": "1"},
    })
    assert r.status_code == 200
    assert a.heartbeat()["launch_version"] == v0 + 1
    h.admin("PUT", f"/workers/{b.id}/launch_config", json={"args": {"--disable-xformers": None, "--port": "8200"}})

    ea = a.h.client.get("/worker/v1/launch_config", headers=a.headers).json()
    eb = b.h.client.get("/worker/v1/launch_config", headers=b.headers).json()
    assert "--disable-xformers" in ea["argv"] and "--disable-xformers" not in eb["argv"]
    assert ea["port"] == 8199 and eb["port"] == 8200
    for flag in ("--listen", "--disable-auto-launch", "--disable-assets"):
        assert flag in ea["argv"]
    assert ea["env"] == {"PYTHONUTF8": "1"}
    assert eb["version"] == ea["version"] + 1

    eff = h.admin("GET", f"/workers/{b.id}/launch_config/effective").json()
    assert eff["argv"] == eb["argv"]


def test_launch_config_validation(h):
    assert h.admin("PUT", "/launch_config/default", json={"args": {"rm": "-rf"}}).status_code == 422
    assert h.admin("PUT", "/launch_config/default", json={"args": {"--x": ["a"]}}).status_code == 422
    assert h.admin("PUT", "/launch_config/default", json={"env": {"A": 1}}).status_code == 422


def test_launch_error_reported(h):
    w = h.worker()
    w.register()
    w.heartbeat(launch_version=3, launch_error={"version": 4, "message": "ComfyUI 啟動逾時"})
    eff = h.admin("GET", f"/workers/{w.id}/launch_config/effective").json()
    assert eff["applied_version"] == 3 and eff["launch_error"]["version"] == 4
    workers = h.client.get("/api/v1/workers").json()["workers"]
    assert workers[0]["launch_error"]["message"] == "ComfyUI 啟動逾時"


def test_delete_offline_worker(h):
    w = h.worker()
    w.register()
    assert h.admin("DELETE", f"/workers/{w.id}").status_code == 409
    h.clock.advance(31)
    h.reap()
    assert h.admin("DELETE", f"/workers/{w.id}").status_code == 200
    r = h.client.post("/worker/v1/heartbeat", json={"comfyui_state": "running"}, headers=w.headers)
    assert r.status_code == 410  # 要重新註冊
