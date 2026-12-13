"""会话与配对（§4.2）：6 位配对码 → HttpOnly cookie；同源限速防爆破。"""

from __future__ import annotations

import secrets
import threading
import time
from collections import deque

COOKIE_NAME = "rh_session"

PAIR_FAIL_LIMIT = 5        # 同一来源地址窗口内失败上限
PAIR_WINDOW_S = 60.0
PAIR_LOCKOUT_S = 60.0


class PairLockoutError(Exception):
    """来源地址配对失败过多被锁。"""


class SessionManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._pairing_code = "%06d" % secrets.randbelow(1000000)
        self._sessions = {}                  # token -> {"id": str, "created": ts}
        self._fails = {}                     # source -> deque[ts]

    @property
    def pairing_code(self):
        return self._pairing_code

    def _check_lockout(self, source):
        now = time.monotonic()
        fails = self._fails.get(source)
        if fails:
            while fails and now - fails[0] > PAIR_WINDOW_S:
                fails.popleft()
            if len(fails) >= PAIR_FAIL_LIMIT and now - fails[-1] < PAIR_LOCKOUT_S:
                raise PairLockoutError(
                    "配对失败过多，来源 %s 已锁定 %.0f s" % (source, PAIR_LOCKOUT_S))

    def pair(self, code, source):
        """配对成功返回 (token, session_id)；失败返回 None（内部计数）。"""
        with self._lock:
            self._check_lockout(source)
            if secrets.compare_digest(str(code).strip(), self._pairing_code):
                token = secrets.token_hex(16)
                self._sessions[token] = {
                    "id": "s-%s" % secrets.token_hex(6), "created": time.time()}
                return token, self._sessions[token]["id"]
            self._fails.setdefault(source, deque()).append(time.monotonic())
            return None

    def lookup(self, token):
        """token -> session id；无效返回 None。"""
        if not token:
            return None
        with self._lock:
            sess = self._sessions.get(token)
            return sess["id"] if sess else None

    def close(self, token):
        with self._lock:
            return self._sessions.pop(token, None) is not None

    @staticmethod
    def cookie_header(token):
        return "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (COOKIE_NAME, token)
