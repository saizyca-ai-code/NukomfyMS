"""上游送出流程裡「依賴目標機器」的幾個函式的 Farm 版（docs/DESIGN.md §9.1）。

回傳格式跟上游對應的函式一樣，讓 `gui/submit_panel.py` 只需要在呼叫處
分流。不 import Qt。
"""

import logging

from Nukomfy.farm import jobs as farm_jobs
from Nukomfy.farm import target

_log = logging.getLogger(__name__)

# Dispatcher job 狀態 → 上游 `nfy_status_str`
_JOB_STATUS_MAP = {
    'completed': 'completed',
    'failed': 'failed',
    'canceled': 'cancelled',
    'queued': 'pending',
    'suspended': 'pending',
    'running': 'running',
}


def check_machine(machine, client=None):
    """對應 `client.machines.check_machine`：`{online, availability, ...}`。

    另外帶 `workers_online`、`workers_idle`、`tasks_queued`。
    """
    c = client or target.client(timeout=5.0)
    try:
        p = c.ping(timeout=5.0) or {}
    except Exception as e:
        return {'online': False, 'error': str(e)}
    if not p.get('ok'):
        return {'online': False, 'error': 'Unexpected response from the Farm.'}
    return {
        'online': True,
        'availability': 'available',
        'os': 'Windows',
        'workers_online': int(p.get('workers_online') or 0),
        'workers_idle': int(p.get('workers_idle') or 0),
        'tasks_queued': int(p.get('tasks_queued') or 0),
        'tasks_running': int(p.get('tasks_running') or 0),
    }


def find_my_in_flight(submitted_by, submitter_host, nk_file, node_name, client=None):
    """對應 `_find_my_in_flight_for_gizmo`（N18）。連不上時回空清單（跟上游一樣）。"""
    c = client or target.client(timeout=5.0)
    try:
        r = c.list_jobs(submitted_by=submitted_by,
                        status=farm_jobs.ACTIVE_JOB_STATES, limit=1000)
    except Exception as e:
        _log.warning('Farm in-flight check failed: %s', e)
        return []
    return farm_jobs.inflight_from_jobs(
        (r or {}).get('jobs'), submitted_by, submitter_host, nk_file, node_name)


def cancel_job(job, client=None):
    """對應 `_cancel_in_flight_job`：取消整個 Farm job（best-effort）。"""
    jid = job.get('farm_job_id') or job.get('prompt_id')
    if not jid:
        return
    c = client or target.client(timeout=5.0)
    try:
        c.job_action(jid, 'cancel')
    except Exception as e:
        _log.warning('Cancel Farm job %s failed: %s', jid, e)


def fetch_job_status(job_id, client=None):
    """對應 `comfy_api.fetch_job_status`：`(kind, item)`，kind 為 ok／not_found／unreachable。"""
    from Nukomfy.farm.api import FarmError
    c = client or target.client(timeout=5.0)
    try:
        j = c.get_job(job_id)
    except FarmError as e:
        if e.status == 404:
            return ('not_found', None)
        return ('unreachable', None)
    return ('ok', {'prompt_id': job_id,
                   'nfy_status_str': _JOB_STATUS_MAP.get(j.get('status'), 'pending')})


def finalize_and_submit(batch, client=None):
    """送出收集好的 Farm job。成功回 Dispatcher 的 job dict（含 `warnings`）。"""
    try:
        from Nukomfy.client.comfy_api import _extract_input_cache_dirs
        dirs = set()
        for t in batch.tasks:
            dirs.update(_extract_input_cache_dirs(t['prompt']))
        batch.metadata['input_cache_dirs'] = sorted(dirs)
    except Exception:
        _log.exception('Farm: input cache dirs extraction failed (non-fatal)')
    return batch.submit(client or target.client(timeout=60.0))


def rollback_local(prompt_ids):
    """Farm job 沒送成：刪掉這次寫進本機紀錄的項目（也會清掉輸入快取 in-use 標記）。"""
    from Nukomfy.data import submit_history
    from Nukomfy.data.input_cache_writer import clear_in_use_for_prompt
    for pid in prompt_ids or []:
        try:
            submit_history.delete_entry(pid)
        except Exception:
            _log.exception('Farm rollback: delete local entry %s failed', pid)
        try:
            clear_in_use_for_prompt(pid)
        except Exception:
            pass


def suite_farm_worker(machine_url):
    """這台 ComfyUI 是不是由 Farm 的 Worker 管理（Suite ping 的 `farm_worker`，N24）。

    回傳 Worker 名稱；不是、或連不上時回傳空字串。
    """
    try:
        from Nukomfy.client import manager_client
        payload = manager_client.ping(machine_url, force=True) or {}
    except Exception:
        return ''
    return str(payload.get('farm_worker') or '')


def object_info_source(timeout=2.0):
    """新增 workflow／Sync Parameters 的節點資訊來源（上游 `_find_online_servers` 用）。

    有設定 Farm、Dispatcher 連得到且有 online 的算圖機時，回傳 Farm 虛擬機器的
    網址（`<Dispatcher>/api/v1`，`/object_info/{type}` 是合併後的節點資訊）；
    否則回傳空字串。
    """
    if not target.farm_enabled():
        return ''
    try:
        p = target.client(timeout=timeout).ping(timeout=timeout) or {}
    except Exception:
        return ''
    if not p.get('ok') or not int(p.get('workers_online') or 0):
        return ''
    return target.FarmMachine().url
