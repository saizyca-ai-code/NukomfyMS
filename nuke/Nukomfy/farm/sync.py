"""把 Farm 上 task 的結果寫回本機送出紀錄（My Jobs 的 History、Read Outputs 用）。

上游 Render Manager 只會跟機器清單裡的 ComfyUI 對帳；機器欄位是 Farm 的
紀錄由這裡處理：查 Dispatcher，已結束的 task 用上游的
`persist_terminal_state` 凍結。Dispatcher 查不到的 prompt_id（例如 Farm
資料庫被清掉）不動，交給上游的 lost_job_timeout_days 處理。
"""

import logging

from Nukomfy.farm import jobs as farm_jobs
from Nukomfy.farm import target

_log = logging.getLogger(__name__)


def pending_farm_prompt_ids(history):
    return [e.get('prompt_id') for e in history or []
            if target.is_farm_url(e.get('nfy_machine_url'))
            and not e.get('nfy_terminal_persisted')
            and e.get('prompt_id')]


def sync_local_history(client=None):
    """回傳這次寫入 terminal 狀態的筆數。連不上 Dispatcher 時回 0（下次再試）。"""
    from Nukomfy.data import submit_history
    pids = pending_farm_prompt_ids(submit_history.get_history())
    if not pids:
        return 0
    c = client or target.client(timeout=5.0)
    if not c.base:
        return 0
    try:
        tasks = c.tasks_by_prompt(pids)
    except Exception as e:
        _log.debug('Farm history sync skipped: %s', e)
        return 0
    n = 0
    for t in tasks:
        term = farm_jobs.terminal_from_task(t)
        if term is None:
            continue
        status, duration, err = term
        try:
            submit_history.persist_terminal_state(
                t['prompt_id'], status, duration, execution_error=err)
            n += 1
        except Exception:
            _log.exception('Farm history sync failed for %s', t.get('prompt_id'))
    return n


def prompt_alive_or_unreachable(prompt_id, client=None):
    """給輸入快取清理用（上游 `_is_job_alive_or_unreachable` 的 Farm 版）。

    保守：連不上、查不到（可能剛送出）都當作還在用，只有 Dispatcher 明確
    回報已結束才回 False。
    """
    c = client or target.client(timeout=5.0)
    if not c.base:
        return True
    try:
        tasks = c.tasks_by_prompt([prompt_id])
    except Exception:
        return True
    if not tasks:
        return True
    return farm_jobs.terminal_from_task(tasks[0]) is None
