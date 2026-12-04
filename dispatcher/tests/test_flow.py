"""送出 → lease → 執行 → 完成；失聯重排；取消；重試。"""


def test_submit_lease_complete(h):
    w = h.worker()
    w.register()
    r = h.submit()
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["status"] == "queued" and job["warnings"] == []
    assert job["tasks"][0]["prompt_id"] == "job-1-p0"

    got = w.lease()
    assert got["prompt_id"] == "job-1-p0"
    assert got["extra_data"] == {"nfy_job_id": "job-1"}
    assert w.lease() is None  # 一台一個 slot（N14）

    assert w.post(f"/tasks/{got['task_id']}/started").status_code == 200
    hb = w.heartbeat(task={"task_id": got["task_id"], "progress": 0.5, "current_node": "3"})
    assert hb["commands"] == []
    j = h.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert j["status"] == "running" and j["tasks"][0]["progress"] == 0.5
    assert j["tasks"][0]["worker"]["comfyui_url"] == "http://render-01:8188"

    assert w.post(f"/tasks/{got['task_id']}/complete").status_code == 200
    j = h.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert j["status"] == "completed" and j["finished_at"]


def test_resubmit_same_nfy_job_id_returns_existing(h):
    r1 = h.submit()
    r2 = h.submit()
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]


def test_duplicate_prompt_id_other_job_rejected(h):
    h.submit("job-1")
    body = h.client.get(f"/api/v1/jobs/{h.submit('job-1').json()['id']}").json()
    r = h.client.post("/api/v1/jobs", json={"nfy_job_id": "job-2", "tasks": [
        {"prompt_id": body["tasks"][0]["prompt_id"], "prompt": {}}]})
    assert r.status_code == 409


def test_no_compatible_worker_warning(h):
    h.worker(nodes=["SaveImage"]).register()
    r = h.submit(nodes=("SomeCustomNode",))
    assert r.json()["warnings"][0]["code"] == "no_compatible_worker"


def test_node_mismatch_not_leased(h):
    w = h.worker(nodes=["SaveImage"])
    w.register()
    h.submit(nodes=("KSampler", "SaveImage"))
    assert w.lease() is None


def test_worker_lost_requeues_to_other_worker(h):
    a, b = h.worker("a"), h.worker("b")
    a.register()
    b.register()
    h.submit()
    got = a.lease()
    a.post(f"/tasks/{got['task_id']}/started")

    # a 不再心跳；b 持續心跳
    h.clock.advance(61)
    b.heartbeat()
    assert h.reap() == {"expired": 1, "offline": 1}
    t = h.client.get(f"/api/v1/tasks/{got['task_id']}").json()
    assert t["status"] == "queued" and t["attempts"][0]["error_code"] == "worker_lost"

    got2 = b.lease()
    assert got2["task_id"] == got["task_id"] and got2["prompt_id"] == got["prompt_id"]  # 重試沿用 prompt_id

    # a 回來回報舊 task：要它中斷（§8.2）
    a_hb = a.heartbeat(task={"task_id": got["task_id"], "progress": 0.9})
    assert {"type": "cancel", "task_id": got["task_id"], "reason": "not_owner"} in a_hb["commands"]
    assert a.post(f"/tasks/{got['task_id']}/complete").status_code == 409


def test_heartbeat_extends_lease(h):
    w = h.worker()
    w.register()
    h.submit()
    got = w.lease()
    for _ in range(5):
        h.clock.advance(20)
        w.heartbeat(task={"task_id": got["task_id"], "progress": 0.1})
        assert h.reap()["expired"] == 0


def test_reregister_requeues_held_task(h):
    w = h.worker()
    w.register()
    h.submit()
    got = w.lease()
    assert w.register()["requeued_tasks"] == 1
    t = h.client.get(f"/api/v1/tasks/{got['task_id']}").json()
    assert t["status"] == "queued"


def test_failure_retry_exclusion_and_give_up(h):
    a, b = h.worker("a"), h.worker("b")
    a.register()
    h.submit()
    # a 失敗 2 次 → 被排除
    for _ in range(2):
        got = a.lease()
        a.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "internal", "message": "boom"})
    t = h.client.get(f"/api/v1/tasks/{got['task_id']}").json()
    assert t["excluded_worker_ids"] == [a.id]
    # 只剩 a 一台可用而且被排除 → 第二次失敗時就該直接失敗
    assert t["status"] == "failed"

    # 重試會清掉排除名單與次數
    r = h.client.post(f"/api/v1/tasks/{got['task_id']}/retry")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    b.register()
    got = b.lease()
    assert got is not None
    b.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "internal"})
    got = a.lease() or b.lease()
    assert got is not None


def test_max_attempts(h):
    ws = [h.worker(f"w{i}") for i in range(4)]
    for w in ws:
        w.register()
    h.submit()
    statuses = []
    for w in ws[:3]:
        got = w.lease()
        r = w.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "internal"})
        statuses.append(r.json()["status"])
    assert statuses == ["queued", "queued", "failed"]


def test_non_retryable(h):
    w = h.worker()
    w.register()
    h.submit()
    got = w.lease()
    r = w.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "invalid_input"})
    assert r.json()["status"] == "failed"


def test_preempted_not_counted(h):
    w = h.worker()
    w.register()
    h.submit()
    for _ in range(5):
        got = w.lease()
        r = w.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "preempted"})
        assert r.json()["status"] == "queued"


def test_cancel_queued_and_running(h):
    w = h.worker()
    w.register()
    job = h.submit(n_tasks=2).json()
    got = w.lease()
    r = h.client.post(f"/api/v1/jobs/{job['id']}/cancel").json()
    states = {t["id"]: t["status"] for t in r["tasks"]}
    other = next(t for t in states if t != got["task_id"])
    assert states[other] == "canceled" and states[got["task_id"]] == "assigned"

    hb = w.heartbeat(task={"task_id": got["task_id"], "progress": 0.2})
    assert {"type": "cancel", "task_id": got["task_id"], "reason": "canceled"} in hb["commands"]
    w.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "canceled"})
    j = h.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert j["status"] == "canceled"


def test_suspend_resume(h):
    w = h.worker()
    w.register()
    job = h.submit().json()
    h.client.post(f"/api/v1/jobs/{job['id']}/suspend")
    assert h.client.get(f"/api/v1/jobs/{job['id']}").json()["status"] == "suspended"
    assert w.lease() is None
    h.client.post(f"/api/v1/jobs/{job['id']}/resume")
    assert w.lease() is not None


def test_partial_failure_and_job_retry(h):
    w = h.worker()
    w.register()
    job = h.submit(n_tasks=2, priority=50).json()
    t1 = w.lease()
    w.post(f"/tasks/{t1['task_id']}/complete")
    t2 = w.lease()
    w.post(f"/tasks/{t2['task_id']}/fail", json={"error_code": "invalid_input"})
    j = h.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert j["status"] == "failed"
    j = h.client.post(f"/api/v1/jobs/{job['id']}/retry").json()
    assert sorted(t["status"] for t in j["tasks"]) == ["completed", "queued"]
    assert j["status"] == "queued"


def test_list_jobs_updated_since(h):
    w = h.worker()
    w.register()
    h.submit("job-a")
    h.clock.advance(1)  # updated_since 用 >=（寧可重複也不漏），同一時刻的變動會再回傳一次
    r = h.client.get("/api/v1/jobs").json()
    since = r["server_time"]
    assert len(r["jobs"]) == 1
    h.clock.advance(1)
    assert h.client.get("/api/v1/jobs", params={"updated_since": since}).json()["jobs"] == []
    h.clock.advance(1)
    got = w.lease()
    r = h.client.get("/api/v1/jobs", params={"updated_since": since}).json()
    assert [j["status"] for j in r["jobs"]] == ["running"]
    since = r["server_time"]
    h.clock.advance(1)
    w.heartbeat(task={"task_id": got["task_id"], "progress": 0.3})
    assert len(h.client.get("/api/v1/jobs", params={"updated_since": since}).json()["jobs"]) == 1


def test_object_info_merged(h):
    h.worker("a", nodes=["A"], object_info={"A": {"v": 1}, "B": {"v": 1}}).register()
    h.clock.advance(1)
    h.worker("b", nodes=["B"], object_info={"B": {"v": 2}, "C": {"v": 2}}).register()
    oi = h.client.get("/api/v1/object_info").json()
    assert oi == {"A": {"v": 1}, "B": {"v": 2}, "C": {"v": 2}}


def test_object_info_inputs_follow_input_order(h):
    # 舊版 Worker 上傳時 key 已被排成字母順序；回傳時要照 input_order 排回來
    info = {"ImageScale": {
        "input": {"required": {"crop": [["disabled", "center"]], "height": ["INT"], "image": ["IMAGE"],
                               "upscale_method": [["lanczos"]], "width": ["INT"]},
                  "optional": {"a_extra": ["INT"]}},
        "input_order": {"required": ["image", "upscale_method", "width", "height", "crop"]},
        "output": ["IMAGE"]},
        "NoOrder": {"input": {"required": {"b": ["INT"], "a": ["INT"]}}}}
    h.worker("a", nodes=list(info), object_info=info).register()
    for url in ("/api/v1/object_info", "/api/v1/object_info/ImageScale"):
        req = h.client.get(url).json()["ImageScale"]["input"]
        assert list(req["required"]) == ["image", "upscale_method", "width", "height", "crop"]
        assert list(req["optional"]) == ["a_extra"]
    assert list(h.client.get("/api/v1/object_info").json()["NoOrder"]["input"]["required"]) == ["b", "a"]


def test_worker_auth(h):
    r = h.client.post("/worker/v1/register", json={"name": "x"}, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_concurrent_lease_no_double_assignment(h):
    from concurrent.futures import ThreadPoolExecutor

    ws = [h.worker(f"w{i}") for i in range(12)]
    for w in ws:
        w.register()
    for i in range(6):
        h.submit(f"job{i}")
    with ThreadPoolExecutor(12) as ex:
        results = list(ex.map(lambda w: w.lease(), ws))
    got = [r["task_id"] for r in results if r]
    assert len(got) == 6 and len(set(got)) == 6


def test_ping_summary(h):
    w = h.worker()
    w.register()
    h.submit("a")
    h.clock.advance(1)
    h.submit("b")
    p = h.client.get("/api/v1/ping").json()
    assert p["workers_online"] == 1 and p["workers_idle"] == 1 and p["tasks_queued"] >= 2
    w.lease()
    p = h.client.get("/api/v1/ping").json()
    assert p["workers_idle"] == 0 and p["tasks_running"] == 1


def test_tasks_by_prompt_id(h):
    job = h.submit("x").json()
    pid = job["tasks"][0]["prompt_id"]
    r = h.client.get("/api/v1/tasks", params={"prompt_ids": f"{pid},nope"}).json()
    assert [t["prompt_id"] for t in r["tasks"]] == [pid]
    assert r["tasks"][0]["status"] == "queued"


def test_object_info_one(h):
    w = h.worker()
    w.register()
    r = h.client.get("/api/v1/object_info/KSampler").json()
    assert "KSampler" in r
    assert h.client.get("/api/v1/object_info/Nope").json() == {}


def test_object_info_not_cached_before_blob_upload(h):
    """inventory 先到、blob 晚到：中間被查詢不能把空結果快取住。"""
    import gzip as _gz
    import hashlib as _hl
    import json as _js
    w = h.worker(nodes=("KSampler",))
    w.register()
    oi = {"NukomfyRead": {"input": {}}}
    raw = _js.dumps(oi).encode()
    digest = _hl.sha256(raw).hexdigest()
    r = h.client.post("/worker/v1/inventory", json={"node_types": ["NukomfyRead"], "object_info_hash": digest},
                      headers=w.headers)
    assert r.json()["object_info_needed"]
    assert "NukomfyRead" not in h.client.get("/api/v1/object_info").json()
    h.client.put(f"/worker/v1/object_info/{digest}", content=_gz.compress(raw), headers=w.headers)
    assert "NukomfyRead" in h.client.get("/api/v1/object_info").json()


def test_oom_excludes_worker_and_counts(h):
    a, b = h.worker("a"), h.worker("b")
    a.register()
    b.register()
    h.submit()
    got = a.lease()
    r = a.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "oom", "message": "CUDA out of memory"})
    assert r.json()["status"] == "queued"
    t = h.client.get(f"/api/v1/tasks/{got['task_id']}").json()
    assert t["excluded_worker_ids"] == [a.id] and t["attempt_count"] == 1
    assert a.lease() is None  # 換台
    assert b.lease()["task_id"] == got["task_id"]


def test_missing_model_not_counted_and_fails_when_all_excluded(h):
    a, b = h.worker("a"), h.worker("b")
    a.register()
    b.register()
    h.submit()
    got = a.lease()
    r = a.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "missing_model", "message": "x.safetensors"})
    assert r.json()["status"] == "queued"
    t = h.client.get(f"/api/v1/tasks/{got['task_id']}").json()
    assert t["attempt_count"] == 0 and t["excluded_worker_ids"] == [a.id]
    got = b.lease()
    r = b.post(f"/tasks/{got['task_id']}/fail", json={"error_code": "missing_node", "message": "FooNode"})
    t = h.client.get(f"/api/v1/tasks/{got['task_id']}").json()
    assert r.json()["status"] == "failed" and t["error"]["message"] == "FooNode"


def test_last_worker_shown_after_finish(h):
    w = h.worker("render-01")
    w.register()
    job = h.submit().json()
    got = w.lease()
    w.post(f"/tasks/{got['task_id']}/started", json={})
    w.post(f"/tasks/{got['task_id']}/complete", json={})
    j = h.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert j["tasks"][0]["worker"] is None
    assert j["tasks"][0]["last_worker"]["name"] == "render-01"
    lst = h.client.get("/api/v1/jobs", params={"with_tasks": 1}).json()["jobs"][0]
    assert lst["tasks"][0]["last_worker"]["name"] == "render-01"


def test_worker_list_shows_running_job(h):
    w = h.worker("render-01")
    w.register()
    job = h.submit().json()
    got = w.lease()
    w.post(f"/tasks/{got['task_id']}/started", json={})
    ws = h.client.get("/api/v1/workers").json()["workers"]
    t = ws[0]["task"]
    assert t["job_id"] == job["id"] and t["job_name"] == job["name"] and "submitted_by" in t
