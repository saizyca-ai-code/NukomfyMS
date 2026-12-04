"""Dispatcher 的 HTTP client（docs/DESIGN.md §7.4）。

只用標準庫 urllib；一律略過系統 proxy（公司 proxy 連不到內網服務）。
"""

import json
import urllib.error
import urllib.parse
import urllib.request

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_UA = {'User-Agent': 'NukomfyMS'}


class FarmError(Exception):
    """Dispatcher 回錯誤或連不上。`status` 是 HTTP 狀態碼（連不上時為 None）。"""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def normalize_base(url):
    """使用者輸入的 Dispatcher 網址 → `http://host:port`（去掉結尾 / 與 /api/v1）。"""
    u = (url or '').strip().rstrip('/')
    if not u:
        return ''
    if '://' not in u:
        u = 'http://' + u
    if u.endswith('/api/v1'):
        u = u[:-len('/api/v1')]
    return u.rstrip('/')


def api_url(base):
    """Farm 虛擬機器的 `url`：`<base>/api/v1`（上游用 `{url}/object_info` 取節點資訊）。"""
    b = normalize_base(base)
    return b + '/api/v1' if b else ''


class FarmClient(object):
    def __init__(self, base_url, timeout=10.0):
        self.base = normalize_base(base_url)
        self.timeout = timeout

    # ------------------------------------------------------------------
    def _request(self, method, path, body=None, params=None, timeout=None, headers=None):
        if not self.base:
            raise FarmError('Farm (Dispatcher) URL is not set.')
        url = self.base + '/api/v1' + path
        if params:
            url += '?' + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None})
        data = None
        headers = dict(_UA, **(headers or {}))
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with _OPENER.open(req, timeout=timeout or self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode('utf-8')).get('detail')
            except Exception:
                detail = None
            raise FarmError(
                'Farm error {}: {}'.format(e.code, detail or e.reason), status=e.code)
        except Exception as e:
            raise FarmError('Cannot reach the Farm ({}): {}'.format(self.base, e))
        if not raw:
            return None
        return json.loads(raw.decode('utf-8'))

    # ------------------------------------------------------------------
    def ping(self, timeout=3.0):
        return self._request('GET', '/ping', timeout=timeout)

    def create_job(self, payload):
        return self._request('POST', '/jobs', body=payload, timeout=60.0)

    def list_jobs(self, submitted_by=None, status=None, updated_since=None,
                  limit=200, with_tasks=False):
        return self._request('GET', '/jobs', params={
            'submitted_by': submitted_by,
            'status': ','.join(status) if isinstance(status, (list, tuple)) else status,
            'updated_since': updated_since,
            'limit': limit,
            'with_tasks': 'true' if with_tasks else None,
        })

    def get_job(self, job_id):
        return self._request('GET', '/jobs/' + urllib.parse.quote(job_id, safe=''))

    def job_action(self, job_id, action):
        """action：cancel／retry／suspend／resume。"""
        return self._request(
            'POST', '/jobs/{}/{}'.format(urllib.parse.quote(job_id, safe=''), action))

    def set_priority(self, job_id, priority):
        return self._request(
            'POST', '/jobs/{}/priority'.format(urllib.parse.quote(job_id, safe='')),
            body={'priority': int(priority)})

    def get_task(self, task_id):
        return self._request('GET', '/tasks/' + urllib.parse.quote(task_id, safe=''))

    def task_action(self, task_id, action):
        return self._request(
            'POST', '/tasks/{}/{}'.format(urllib.parse.quote(task_id, safe=''), action))

    def tasks_by_prompt(self, prompt_ids, timeout=None):
        ids = [p for p in prompt_ids if p]
        out = []
        for i in range(0, len(ids), 200):
            r = self._request('GET', '/tasks', params={'prompt_ids': ','.join(ids[i:i + 200])},
                              timeout=timeout)
            out.extend((r or {}).get('tasks') or [])
        return out

    def list_pools(self):
        return (self._request('GET', '/pools') or {}).get('pools') or []

    def list_workers(self):
        return (self._request('GET', '/workers') or {}).get('workers') or []

    # ------------------------------------------------------------------
    # 管理 API（§7.5、§8.4），header X-NMS-Admin-Password
    # ------------------------------------------------------------------
    def admin(self, method, path, password, body=None):
        return self._request(method, '/admin' + path, body=body,
                             headers={'X-NMS-Admin-Password': password or ''})

    def admin_check(self, password):
        return self.admin('GET', '/check', password)

    def set_worker_mode(self, password, worker_id, mode):
        return self.admin('POST', '/workers/{}/mode'.format(worker_id), password, {'mode': mode})

    def comfyui_action(self, password, worker_id, action, force=False):
        return self.admin('POST', '/workers/{}/comfyui'.format(worker_id), password,
                          {'action': action, 'force': bool(force)})

    def delete_worker(self, password, worker_id):
        return self.admin('DELETE', '/workers/{}'.format(worker_id), password)

    def set_worker_pools(self, password, worker_id, pool_ids):
        return self.admin('PUT', '/workers/{}/pools'.format(worker_id), password,
                          {'pool_ids': list(pool_ids)})

    def create_pool(self, password, name, description=''):
        return self.admin('POST', '/pools', password, {'name': name, 'description': description})

    def update_pool(self, password, pool_id, name, description=''):
        return self.admin('PATCH', '/pools/{}'.format(pool_id), password,
                          {'name': name, 'description': description})

    def delete_pool(self, password, pool_id):
        return self.admin('DELETE', '/pools/{}'.format(pool_id), password)

    def get_launch(self, password, worker_id=None):
        path = '/workers/{}/launch_config'.format(worker_id) if worker_id else '/launch_config/default'
        return self.admin('GET', path, password)

    def put_launch(self, password, config, worker_id=None):
        path = '/workers/{}/launch_config'.format(worker_id) if worker_id else '/launch_config/default'
        return self.admin('PUT', path, password, {'args': config.get('args') or {},
                                                  'env': config.get('env') or {}})

    def effective_launch(self, password, worker_id):
        return self.admin('GET', '/workers/{}/launch_config/effective'.format(worker_id), password)

    def apply_launch(self, password, worker_id, now=False):
        return self.admin('POST', '/workers/{}/launch_config/apply'.format(worker_id), password,
                          {'now': bool(now)})
