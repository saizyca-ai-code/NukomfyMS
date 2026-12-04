"""Nuke 端 Farm 邏輯（docs/DESIGN.md §9.1、§9.3）。"""

from Nukomfy.farm import api, compat, jobs, sync, target


def _prompt(cache_dir="//server/share/cache/a"):
    return {
        "1": {"class_type": "NukomfyRead", "inputs": {"file_path": cache_dir + "/in.####.exr"}},
        "2": {"class_type": "KSampler", "inputs": {}},
        "3": {"class_type": "SaveImage", "inputs": {}},
    }


def _batch(n=2, user="artist", nk="X:/shot/comp_v001.nk", node="Nukomfy_Upscale", priority=60):
    b = jobs.FarmBatch(
        name=jobs.job_name(nk, node), submitted_by=user, submitter_host="ws-01",
        priority=priority,
        metadata=jobs.build_metadata(nk, node, "Upscale", ["//server/share/out/up.####.exr"], n))
    for i in range(n):
        b.add(_prompt(), {"nfy_job_id": "local{}".format(i), "nfy_batch_index": i + 1})
    return b


# ---------------------------------------------------------------- 純邏輯

def test_normalize_base():
    assert api.normalize_base("dispatcher.example.local:8700/") == "http://dispatcher.example.local:8700"
    assert api.normalize_base("http://192.0.2.10:8700/api/v1") == "http://192.0.2.10:8700"
    assert api.api_url("http://192.0.2.10:8700") == "http://192.0.2.10:8700/api/v1"
    assert api.normalize_base("  ") == ""


def test_is_farm_url():
    assert target.is_farm_url("http://192.0.2.10:8700/api/v1")
    assert not target.is_farm_url("http://192.0.2.20:8188")
    assert not target.is_farm_url("")


def test_farm_machine_looks_like_machine():
    m = target.FarmMachine("http://192.0.2.10:8700")
    assert m.url == "http://192.0.2.10:8700/api/v1"
    assert m.to_persistable_url() == m.url and target.is_farm_url(m.url)
    from Nukomfy.client.path_substitution import get_machine_os, OS_WINDOWS
    assert get_machine_os(m) == OS_WINDOWS
    assert target.is_farm_machine(m)


def test_batch_payload():
    b = _batch(3)
    p = b.payload()
    assert p["nfy_job_id"].startswith("nms-") and p["priority"] == 60
    assert p["name"] == "comp_v001.nk / Nukomfy_Upscale"
    assert len(p["tasks"]) == 3 and len(set(b.prompt_ids)) == 3
    assert p["metadata"]["batch_count"] == 3
    assert p["tasks"][1]["extra_data"]["nfy_batch_index"] == 2


def test_inflight_matching():
    js = [
        {"id": "j1", "status": "running", "submitted_by": "artist", "submitter_host": "ws-01",
         "metadata": {"nk_file": "a.nk", "node_name": "N1", "output_paths": ["o"], "input_cache_dirs": ["c"]}},
        {"id": "j2", "status": "completed", "submitted_by": "artist", "submitter_host": "ws-01",
         "metadata": {"nk_file": "a.nk", "node_name": "N1"}},
        {"id": "j3", "status": "queued", "submitted_by": "artist", "submitter_host": "ws-01",
         "metadata": {"nk_file": "a.nk", "node_name": "N2"}},
        {"id": "j4", "status": "queued", "submitted_by": "other", "submitter_host": "ws-01",
         "metadata": {"nk_file": "a.nk", "node_name": "N1"}},
        {"id": "j5", "status": "suspended", "submitted_by": "artist", "submitter_host": "ws-01",
         "metadata": {"nk_file": "a.nk", "node_name": "N1"}},
    ]
    got = jobs.inflight_from_jobs(js, "artist", "ws-01", "a.nk", "N1")
    assert [g["farm_job_id"] for g in got] == ["j1", "j5"]
    assert got[0]["_queue_state"] == "running" and got[1]["_queue_state"] == "pending"
    assert got[0]["nfy_output_paths"] == ["o"] and got[0]["input_cache_dirs"] == ["c"]


def test_terminal_mapping():
    assert jobs.terminal_from_task({"status": "running"}) is None
    st, dur, err = jobs.terminal_from_task({
        "status": "completed", "started_at": "2026-01-01T00:00:00.000000Z",
        "finished_at": "2026-01-01T00:00:12.500000Z"})
    assert st == "completed" and dur == 12.5 and err is None
    st, _d, err = jobs.terminal_from_task({"status": "failed", "error": {"code": "comfy_error", "message": "boom"}})
    assert st == "failed" and err["exception_message"] == "boom"
    assert jobs.terminal_from_task({"status": "canceled"})[0] == "cancelled"


def test_merge_jobs_keeps_newest():
    cur = {"a": {"id": "a", "updated_at": "2026-01-01T00:00:02Z", "status": "running"}}
    out = jobs.merge_jobs(cur, [{"id": "a", "updated_at": "2026-01-01T00:00:01Z", "status": "queued"},
                                {"id": "b", "updated_at": "2026-01-01T00:00:01Z"}])
    assert out["a"]["status"] == "running" and "b" in out


# ---------------------------------------------------------------- 對真的 Dispatcher

def test_check_machine(farm):
    c = api.FarmClient(farm.base)
    r = compat.check_machine(None, client=c)
    assert r["online"] and r["workers_online"] == 0
    farm.worker()
    assert compat.check_machine(None, client=c)["workers_idle"] == 1
    bad = compat.check_machine(None, client=api.FarmClient("http://127.0.0.1:9"))
    assert not bad["online"] and bad["error"]


def test_object_info_through_upstream_fetch(farm):
    """上游 fetch_object_info(m.url) 對 Farm 虛擬機器要能用（含逐一查詢的備援路徑）。"""
    farm.worker(nodes=("KSampler", "SaveImage"))
    from Nukomfy.workflows.workflow_converter import fetch_object_info
    m = target.FarmMachine(farm.base)
    info = fetch_object_info(m.url, {"KSampler", "Missing"})
    assert info["KSampler"] and not info["Missing"]


def test_submit_inflight_cancel_and_wait(farm):
    c = api.FarmClient(farm.base)
    farm.worker()
    b = _batch(2)
    compat.finalize_and_submit(b, client=c)
    job = c.list_jobs()["jobs"][0]
    assert job["status"] == "queued" and job["metadata"]["input_cache_dirs"] == ["//server/share/cache/a"]

    got = compat.find_my_in_flight("artist", "ws-01", "X:/shot/comp_v001.nk", "Nukomfy_Upscale", client=c)
    assert len(got) == 1 and got[0]["farm_job_id"] == job["id"]
    assert got[0]["input_cache_dirs"] == ["//server/share/cache/a"]

    assert compat.fetch_job_status(job["id"], client=c)[1]["nfy_status_str"] == "pending"
    compat.cancel_job(got[0], client=c)
    kind, item = compat.fetch_job_status(job["id"], client=c)
    assert kind == "ok" and item["nfy_status_str"] == "cancelled"
    assert compat.fetch_job_status("nope", client=c)[0] == "not_found"
    assert compat.find_my_in_flight("artist", "ws-01", "X:/shot/comp_v001.nk", "Nukomfy_Upscale", client=c) == []


def test_same_submit_id_is_idempotent(farm):
    c = api.FarmClient(farm.base)
    b = _batch(1)
    first = b.submit(c)
    again = b.submit(c)
    assert first["id"] == again["id"]


def test_priority_and_actions(farm):
    c = api.FarmClient(farm.base)
    jid = _batch(1).submit(c)["id"]
    assert c.set_priority(jid, 5)["priority"] == 5
    assert c.job_action(jid, "suspend")["status"] == "suspended"
    assert c.job_action(jid, "resume")["status"] == "queued"
    try:
        c.set_priority(jid, 500)
    except api.FarmError as e:
        assert e.status == 422
    else:
        raise AssertionError("expected 422")


def test_sync_local_history_and_cache_alive(farm, local_db):
    from Nukomfy.data import submit_history
    c = api.FarmClient(farm.base)
    w = farm.worker()
    b = _batch(2)
    m = target.FarmMachine(farm.base)
    for pid in b.prompt_ids:
        submit_history.record_submit(
            prompt_id=pid, machine_name=m.name, machine_url=m.to_persistable_url(),
            workflow_name="Upscale", frame_range=[], nk_file="a.nk", node_name="N",
            output_paths=[], batch_count=2, nfy_submitted_by="artist", nfy_job_id=pid[:8])
    b.submit(c)
    assert sync.pending_farm_prompt_ids(submit_history.get_history())

    assert sync.prompt_alive_or_unreachable(b.prompt_ids[0], client=c) is True
    t1 = farm.lease(w)
    farm.finish(w, t1["task_id"], ok=True)
    t2 = farm.lease(w)
    farm.finish(w, t2["task_id"], ok=False)
    assert sync.prompt_alive_or_unreachable(t1["prompt_id"], client=c) is False
    assert sync.prompt_alive_or_unreachable("unknown", client=c) is True  # 查不到：保守
    assert sync.prompt_alive_or_unreachable("x", client=api.FarmClient("http://127.0.0.1:9")) is True

    assert sync.sync_local_history(client=c) == 2
    hist = {e["prompt_id"]: e for e in submit_history.get_history()}
    assert hist[t1["prompt_id"]]["nfy_status_str"] == "completed"
    assert hist[t2["prompt_id"]]["nfy_status_str"] == "failed"
    assert sync.sync_local_history(client=c) == 0


def test_rollback_local(local_db):
    from Nukomfy.data import submit_history
    submit_history.record_submit(
        prompt_id="p1", machine_name="Farm", machine_url="http://x/api/v1",
        workflow_name="w", frame_range=[], nk_file="a.nk", node_name="N",
        output_paths=[], batch_count=1)
    compat.rollback_local(["p1", "missing"])
    assert submit_history.get_history() == []


def test_settings_keys(farm_settings, farm):
    assert target.farm_enabled() and target.dispatcher_base() == farm.base
    assert target.default_priority() == 50
    assert not target.farm_only()
