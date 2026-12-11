"""Farm 當成送出目標：設定判斷與「虛擬機器」物件。

上游的送出流程處處用到 `Machine`（`m.url`、`m.name`、`m.info['os']`、
`m.to_persistable_url()`）。Farm 用一個同樣介面的物件代入：

- `url` = `<Dispatcher>/api/v1`：上游的 `fetch_object_info(m.url)` 會打
  `/api/v1/object_info`，拿到所有 online Worker 合併的節點資訊。
- `info['os']` = Windows：算圖機都是 Windows（N8），路徑轉換照 Windows 處理。
- 本機送出紀錄的 `machine_url` 也記這個網址，用 `is_farm_url` 辨識。
"""

from Nukomfy.farm.api import FarmClient, api_url, normalize_base

FARM_MACHINE_ID = '__nukomfyms_farm__'
FARM_NAME = 'Farm'


def _settings():
    from Nukomfy.core.settings import settings
    return settings


def dispatcher_base():
    try:
        return normalize_base(_settings().farm_dispatcher_url)
    except Exception:
        return ''


def farm_enabled():
    """有設定 Dispatcher 網址才顯示 Farm。"""
    return bool(dispatcher_base())


def farm_only():
    """管理者鎖定只能送 Farm（N16）；沒設定 Dispatcher 時不生效，避免完全不能送。"""
    try:
        return farm_enabled() and bool(_settings().farm_only)
    except Exception:
        return False


def default_priority():
    try:
        return max(0, min(100, int(_settings().farm_default_priority)))
    except Exception:
        return 50


def client(timeout=10.0):
    return FarmClient(dispatcher_base(), timeout=timeout)


def is_farm_url(url):
    """本機紀錄或輸入快取 in-use 項目的 machine_url 是否指向 Farm。

    一般 ComfyUI 機器的網址不會以 `/api/v1` 結尾；用結尾判斷，Dispatcher
    網址日後改了也認得出舊紀錄。
    """
    return bool(url) and str(url).rstrip('/').endswith('/api/v1')


class FarmMachine(object):
    """跟 `Nukomfy.client.machines.Machine` 同介面的 Farm 目標。"""

    def __init__(self, base=None):
        self.id = FARM_MACHINE_ID
        self.name = FARM_NAME
        self.url = api_url(base if base is not None else dispatcher_base())
        self.enabled = True
        self.locked = True
        self.hidden_url = False
        self.info = {'os': 'Windows', 'online': True}

    def to_dict(self):
        return {'id': self.id, 'name': self.name, 'url': self.url,
                'enabled': True, 'hidden_url': False}

    def to_persistable_url(self):
        return self.url

    def __repr__(self):
        return '<FarmMachine {}>'.format(self.url)


def is_farm_machine(m):
    return isinstance(m, FarmMachine) or getattr(m, 'id', None) == FARM_MACHINE_ID
