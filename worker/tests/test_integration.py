"""Worker ＋ Dispatcher ＋ 假 ComfyUI 的整合測試（M1 完成條件：送 prompt 跑完回報、失聯重排）。"""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.request

from conftest import HERE, WorkerProc, free_port, kill_tree, wait_for


def sleep_prompt(seconds=0.3):
    return {"1": {"class_type": "Sleep", "inputs": {"seconds": seconds}}, "2": {"class_type": "SaveImage", "inputs": {}}}


def job_status(d, job_id, *states):
    j = d.job(job_id)
    return j if j and j["status"] in states else None


def test_submit_runs_and_completes(farm):
    d = farm.dispatcher
    farm.add_worker("w1")
    w = wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running" and x["node_count"] and x, 40,
                 "Worker 沒有就緒")
    assert w["launch_applied_version"] == w["launch_version"]
    assert w["gpus"][0]["name"] == "Fake GPU"

    job = d.submit("j1", [sleep_prompt(), sleep_prompt()])
    assert job["warnings"] == []
    done = wait_for(lambda: job_status(d, job["id"], "completed", "failed"), 40, "job 沒有完成")
    assert done["status"] == "completed"
    assert all(t["progress"] == 1.0 for t in done["tasks"])

    oi = d.get("/api/v1/object_info")
    assert "Sleep" in oi
    # Worker 上傳時不能把輸入排成字母順序（workflow 轉換照這個順序對應 widget 值）
    assert list(oi["KSampler"]["input"]["required"]) == ["seed", "cfg", "model"]


def test_failure_retries_then_fails(farm):
    d = farm.dispatcher
    farm.add_worker("w1")
    wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running" and x["node_count"], 40, "Worker 沒有就緒")
    job = d.submit("jf", [{"1": {"class_type": "Fail", "inputs": {}}}])
    done = wait_for(lambda: job_status(d, job["id"], "failed"), 40, "job 沒有失敗")
    t = d.task(done["tasks"][0]["id"])
    # 只有一台：同一台失敗 2 次就被排除，沒有別台可用 → 失敗
    assert [a["error_code"] for a in t["attempts"]] == ["internal", "internal"]
    assert "故意失敗" in t["error"]["message"]


def test_cancel_running(farm):
    d = farm.dispatcher
    farm.add_worker("w1")
    wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running" and x["node_count"], 40, "Worker 沒有就緒")
    job = d.submit("jc", [sleep_prompt(30)])
    wait_for(lambda: job_status(d, job["id"], "running"), 20, "job 沒有開始")
    d.post(f"/api/v1/jobs/{job['id']}/cancel")
    done = wait_for(lambda: job_status(d, job["id"], "canceled"), 20, "job 沒有取消")
    assert done["tasks"][0]["status"] == "canceled"


def test_launch_config_change_and_fallback(farm):
    d = farm.dispatcher
    farm.add_worker("w1")
    w = wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running" and x["node_count"] and x, 40,
                 "Worker 沒有就緒")
    v0 = w["launch_applied_version"]

    # 換 port：Worker 空閒時重啟 ComfyUI 套用
    new_port = free_port()
    farm.set_port("w1", new_port)
    w = wait_for(lambda: (x := d.worker("w1")) and x["launch_applied_version"] == v0 + 1
                 and x["comfyui_state"] == "running" and x, 40, "新參數沒有套用")
    assert w["comfyui_url"].endswith(f":{new_port}")

    # 錯誤的參數：啟動失敗 → 退回上一組、回報 launch_error
    d.put(f"/api/v1/admin/workers/{w['id']}/launch_config", {"args": {"--port": str(new_port), "--fail-start": True}})
    w = wait_for(lambda: (x := d.worker("w1")) and x["launch_error"] and x["comfyui_state"] == "running" and x, 60,
                 "沒有回報 launch_error")
    assert w["launch_error"]["version"] == v0 + 2
    assert w["launch_applied_version"] == v0 + 1  # 仍在用上一組
    assert "fail-start" in w["launch_error"]["log_tail"]

    # 退回後仍可工作
    job = d.submit("jl", [sleep_prompt()])
    assert wait_for(lambda: job_status(d, job["id"], "completed"), 30, "退回後沒有完成 job")


def test_worker_lost_requeues_to_other(farm, tmp_path):
    d = farm.dispatcher
    a = farm.add_worker("a")
    wait_for(lambda: (x := d.worker("a")) and x["comfyui_state"] == "running" and x["node_count"], 40, "a 沒有就緒")
    job = d.submit("jw", [sleep_prompt(60)])
    wait_for(lambda: (j := job_status(d, job["id"], "running")) and j["tasks"][0]["worker"]["name"] == "a", 20,
             "a 沒有開始")

    # a 整台消失（Worker 與它的 ComfyUI 一起砍掉）
    a.kill()

    # b：attach 到另一個（假）ComfyUI
    port = free_port()
    comfy = subprocess.Popen([sys.executable, str(HERE / "fake_comfy.py"), "--port", str(port)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        bdir = tmp_path / "b"
        bdir.mkdir()
        (bdir / "worker.yaml").write_text(
            f"dispatcher_url: {d.url}\nworker_token: {d.token}\nname: b\n"
            f"comfyui:\n  mode: attach\n  url: http://127.0.0.1:{port}\n", encoding="utf-8")
        b = WorkerProc.__new__(WorkerProc)
        b.dir, b.name = bdir, "b"
        b.start()
        try:
            # lease 過期（6 秒）→ worker_lost 重排 → b 接手；改短任務讓 b 做完
            t = wait_for(lambda: (x := d.task(job["tasks"][0]["id"])) and x["attempts"]
                         and x["attempts"][0]["error_code"] == "worker_lost" and x, 40, "沒有收回 a 的 lease")
            done = wait_for(lambda: job_status(d, job["id"], "completed", "failed"), 120, "b 沒有做完")
            assert done["status"] == "completed"
            t = d.task(done["tasks"][0]["id"])
            assert t["attempts"][-1]["status"] == "completed"
            assert t["worker"] is None
            # 同一個 prompt_id 送進了 b 的 ComfyUI
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            import json
            received = json.loads(opener.open(f"http://127.0.0.1:{port}/debug/received").read())
            assert received[0]["prompt_id"] == "jw-p0"
            assert received[0]["extra_data"] == {"nfy_job_id": "jw"}
        finally:
            b.kill()
    finally:
        kill_tree(comfy)


def test_comfy_crash_requeues_and_restarts(farm):
    d = farm.dispatcher
    farm.add_worker("w1")
    wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running" and x["node_count"], 40, "Worker 沒有就緒")
    job = d.submit("jx", [{"1": {"class_type": "Crash", "inputs": {}}}])
    done = wait_for(lambda: job_status(d, job["id"], "failed"), 120, "job 沒有失敗")
    t = d.task(done["tasks"][0]["id"])
    assert {a["error_code"] for a in t["attempts"]} == {"comfy_crash"}
    # ComfyUI 被重新啟動、可以接下一個工作
    wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running", 40, "ComfyUI 沒有重啟")
    job2 = d.submit("jx2", [sleep_prompt()])
    assert wait_for(lambda: job_status(d, job2["id"], "completed"), 40, "重啟後沒有完成 job")


def _fake_state(d, worker_name):
    import json
    from urllib.parse import urlparse
    port = urlparse(d.worker(worker_name)["comfyui_url"]).port
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return json.loads(opener.open(f"http://127.0.0.1:{port}/debug/state").read())


def test_oom_frees_memory_and_excludes(farm):
    d = farm.dispatcher
    farm.add_worker("w1")
    wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running" and x["node_count"], 40, "Worker 沒有就緒")
    # managed 模式：ComfyUI 帶著 NUKOMFYMS_WORKER（N24）
    assert _fake_state(d, "w1")["nukomfyms_worker"] == "w1"
    job = d.submit("joom", [{"1": {"class_type": "OOM", "inputs": {}}}])
    done = wait_for(lambda: job_status(d, job["id"], "failed"), 40, "job 沒有失敗")
    t = d.task(done["tasks"][0]["id"])
    # 只有一台：記憶體不足立刻排除這台，沒有別台 → 失敗；失敗前先釋放記憶體
    assert [a["error_code"] for a in t["attempts"]] == ["oom"]
    assert _fake_state(d, "w1")["frees"] >= 1


def test_missing_model_and_node(farm):
    d = farm.dispatcher
    farm.add_worker("w1")
    wait_for(lambda: (x := d.worker("w1")) and x["comfyui_state"] == "running" and x["node_count"], 40, "Worker 沒有就緒")
    job = d.submit("jmm", [{"1": {"class_type": "NeedsModel", "inputs": {"ckpt_name": "gone.safetensors"}}}])
    done = wait_for(lambda: job_status(d, job["id"], "failed"), 40, "job 沒有失敗")
    t = d.task(done["tasks"][0]["id"])
    assert [a["error_code"] for a in t["attempts"]] == ["missing_model"]
    assert "gone.safetensors" in t["error"]["message"] and t["attempt_count"] == 0

    ok = d.submit("jok", [{"1": {"class_type": "NeedsModel", "inputs": {"ckpt_name": "have.safetensors"}}}])
    assert wait_for(lambda: job_status(d, ok["id"], "completed", "failed"), 40, "job 沒有完成")["status"] == "completed"
