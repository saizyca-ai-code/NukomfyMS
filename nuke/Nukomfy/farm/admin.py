"""Farm 管理密碼（docs/DESIGN.md N22）。

第一次做管理操作時詢問，記在記憶體到關 Nuke，不寫進任何檔案。
密碼錯誤（401）時清掉，下次再問。不 import Qt，詢問的方式由呼叫端傳入。
"""

from Nukomfy.farm.api import FarmError

_password = None


def clear():
    global _password
    _password = None


def has_password():
    return _password is not None


def run(fn, ask):
    """執行管理操作 `fn(password)`。

    `ask()` 回傳使用者輸入的密碼，取消回傳 None。沒有密碼或密碼錯誤時才問；
    錯了會再問一次。取消時回傳 None。其他錯誤照樣丟出 FarmError。
    """
    global _password
    for _attempt in range(3):
        if _password is None:
            pw = ask()
            if pw is None:
                return None
            _password = pw
        try:
            return fn(_password)
        except FarmError as e:
            if e.status == 401:
                _password = None
                continue
            raise
    raise FarmError('Wrong admin password.', status=401)
