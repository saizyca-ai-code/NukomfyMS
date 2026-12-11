"""Farm job 的純邏輯：組送出內容、重複送出比對、狀態對應。

不 import nuke，可以直接跑自動測試（nuke/tests/test_farm_jobs.py）。
"""

import datetime
import os
import uuid

# Dispatcher job／task 狀態（docs/DESIGN.md §7.3）
ACTIVE_JOB_STATES = ('queued', 'running', 'suspended')
TERMINAL_TASK_MAP = {
    'completed': 'completed',
    'failed': 'failed',
    'canceled': 'cancelled',  # 上游本機紀錄用英式拼法
}


def job_name(nk_path, node_name):
    nk = os.path.basename(nk_path or '') or 'Untitled'
    return '{} / {}'.format(nk, node_name) if node_name else nk


def new_submit_id():
    """這次送出的 id（Dispatcher `jobs.nfy_job_id`，防重複送出）。"""
    return 'nms-' + uuid.uuid4().hex


class FarmBatch(object):
    """收集一次 Render 的所有 batch，最後一次 `POST /api/v1/jobs`（§9.1：一次 Render = 一個 Farm job）。

    `add()` 的回傳值跟上游 `post_prompt` 一樣有 `prompt_id`，讓上游的
    batch 迴圈照常往下走；真正送出在 `submit()`。
    """

    def __init__(self, name, submitted_by, submitter_host, priority=50,
                 pool_ids=None, metadata=None, submit_id=None):
        self.submit_id = submit_id or new_submit_id()
        self.name = name
        self.submitted_by = submitted_by
        self.submitter_host = submitter_host
        self.priority = int(priority)
        self.pool_ids = list(pool_ids or [])
        self.metadata = dict(metadata or {})
        self.tasks = []

    def add(self, prompt, extra_data=None, prompt_id=None,
            frame_first=None, frame_last=None):
        pid = prompt_id or str(uuid.uuid4())
        self.tasks.append({
            'prompt_id': pid,
            'prompt': prompt,
            'extra_data': dict(extra_data or {}),
            'frame_first': frame_first,
            'frame_last': frame_last,
        })
        return {'prompt_id': pid}

    @property
    def prompt_ids(self):
        return [t['prompt_id'] for t in self.tasks]

    def payload(self):
        meta = dict(self.metadata)
        meta.setdefault('batch_count', len(self.tasks))
        return {
            'nfy_job_id': self.submit_id,
            'name': self.name,
            'submitted_by': self.submitted_by,
            'submitter_host': self.submitter_host,
            'priority': self.priority,
            'pool_ids': self.pool_ids,
            'metadata': meta,
            'tasks': self.tasks,
        }

    def submit(self, client):
        if not self.tasks:
            raise ValueError('Nothing to submit.')
        return client.create_job(self.payload())


def build_metadata(nk_file, node_name, workflow_name, output_paths,
                   batch_count, input_cache_dirs=None):
    """Farm 佇列顯示與重複檢查用（§9.1）。"""
    return {
        'nk_file': nk_file or '',
        'node_name': node_name or '',
        'workflow_name': workflow_name or '',
        'output_paths': list(output_paths or []),
        'batch_count': int(batch_count or 1),
        'input_cache_dirs': sorted(set(input_cache_dirs or [])),
    }


def inflight_from_jobs(jobs, submitted_by, submitter_host, nk_file, node_name):
    """從 Dispatcher 的 job 清單找「我從同一個 gizmo 送出、還沒結束的」（N18）。

    回傳跟上游 `_find_my_in_flight_for_gizmo` 同形狀的 dict，讓上游的
    輸入快取衝突、輸出使用中檢查直接沿用：
    `prompt_id`（顯示用，這裡放 job id）、`_queue_state`、
    `nfy_output_paths`、`input_cache_dirs`，另加 `farm_job_id`。
    """
    out = []
    for j in jobs or []:
        if j.get('status') not in ACTIVE_JOB_STATES:
            continue
        if j.get('submitted_by') != submitted_by:
            continue
        if submitter_host and j.get('submitter_host') != submitter_host:
            continue
        meta = j.get('metadata') or {}
        if meta.get('nk_file') != nk_file or meta.get('node_name') != node_name:
            continue
        out.append({
            'prompt_id': j.get('id', ''),
            'farm_job_id': j.get('id', ''),
            '_queue_state': 'running' if j.get('status') == 'running' else 'pending',
            'nfy_output_paths': list(meta.get('output_paths') or []),
            'input_cache_dirs': list(meta.get('input_cache_dirs') or []),
            'nfy_submitted_by': j.get('submitted_by', ''),
            'nfy_submitter_host': j.get('submitter_host', ''),
            'nfy_nk_file': meta.get('nk_file', ''),
            'nfy_node_name': meta.get('node_name', ''),
        })
    return out


def parse_iso(s):
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except ValueError:
        return None


def task_duration(task):
    a, b = parse_iso(task.get('started_at')), parse_iso(task.get('finished_at'))
    if a and b:
        return max(0.0, (b - a).total_seconds())
    return 0


def terminal_from_task(task):
    """Dispatcher task → 本機紀錄的 terminal 狀態；還沒結束回 None。

    回傳 `(status_str, duration, execution_error)`，對應上游
    `submit_history.persist_terminal_state` 的參數。
    """
    status = TERMINAL_TASK_MAP.get(task.get('status'))
    if not status:
        return None
    err = None
    if status == 'failed' and task.get('error'):
        e = task['error']
        if isinstance(e, dict):
            err = {'exception_type': e.get('code') or 'FarmError',
                   'exception_message': e.get('message') or '',
                   'node_type': e.get('node_type') or '',
                   'node_id': e.get('node_id') or ''}
        else:
            err = {'exception_type': 'FarmError', 'exception_message': str(e)}
    return status, task_duration(task), err


def job_progress(job):
    tasks = job.get('tasks')
    if tasks:
        return sum(float(t.get('progress') or 0) for t in tasks) / len(tasks)
    return float(job.get('progress') or 0)


def worker_names(job):
    names = []
    for t in job.get('tasks') or []:
        w = t.get('worker') or {}
        if w.get('name') and t.get('status') in ('assigned', 'running') and w['name'] not in names:
            names.append(w['name'])
    return names


def last_worker_names(job):
    """已結束的 task 最後在哪幾台算（§9.4），依 task 順序、不重複。"""
    names = []
    for t in job.get('tasks') or []:
        w = t.get('last_worker') or {}
        if w.get('name') and w['name'] not in names:
            names.append(w['name'])
    return names


def merge_jobs(current, updates):
    """輪詢結果併入目前的 job 表（以 id 為 key，updated_at 新的贏）。"""
    out = dict(current)
    for j in updates or []:
        jid = j.get('id')
        if not jid:
            continue
        old = out.get(jid)
        if old is None or (j.get('updated_at') or '') >= (old.get('updated_at') or ''):
            out[jid] = j
    return out
