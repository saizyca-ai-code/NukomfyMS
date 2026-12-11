"""Worker token 與管理密碼（N10）。

- Worker token：隨機產生、熵夠高，存 sha256 即可。
- 管理密碼：人設定的，用 scrypt（標準函式庫）存 hash；錯誤次數過多依 IP 暫時封鎖。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

MIN_PASSWORD_LENGTH = 4
_SCRYPT = dict(n=2**15, r=8, p=1, dklen=32, maxmem=128 * 1024 * 1024)


def new_worker_token() -> tuple[str, str]:
    """回傳 (token, sha256 hash)。"""
    token = "nms_wrk_" + secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def check_token(token: str, expected_hash: str) -> bool:
    if not token or not expected_hash:
        return False
    return hmac.compare_digest(token_hash(token), expected_hash)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    b64 = base64.b64encode
    return f"scrypt${b64(salt).decode()}${b64(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, digest_b64 = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    salt = base64.b64decode(salt_b64)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return hmac.compare_digest(digest, base64.b64decode(digest_b64))


class RateLimiter:
    """同一個 IP 在 window 秒內錯 max_fails 次就封鎖 block 秒。"""

    def __init__(self, max_fails: int = 10, window: float = 60.0, block: float = 60.0):
        self.max_fails, self.window, self.block = max_fails, window, block
        self._fails: dict[str, deque] = defaultdict(deque)
        self._blocked: dict[str, float] = {}

    def blocked(self, ip: str) -> bool:
        until = self._blocked.get(ip)
        if until and until > time.monotonic():
            return True
        self._blocked.pop(ip, None)
        return False

    def fail(self, ip: str) -> None:
        now = time.monotonic()
        q = self._fails[ip]
        q.append(now)
        while q and q[0] < now - self.window:
            q.popleft()
        if len(q) >= self.max_fails:
            self._blocked[ip] = now + self.block
            q.clear()

    def success(self, ip: str) -> None:
        self._fails.pop(ip, None)
