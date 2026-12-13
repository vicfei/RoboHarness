"""租约（§5.2）：同一时刻只有一个控制者，2 s 过期，心跳续期。"""

from __future__ import annotations

import threading
import time

from .contract import LEASE_TTL_S


class LeaseAuthority:
    def __init__(self, ttl_s=LEASE_TTL_S):
        self._ttl = ttl_s
        self._lock = threading.Lock()
        self._holder = None        # session id
        self._expires_at = 0.0

    def acquire(self, owner):
        """尝试取租约。返回 (ok, current_holder)。"""
        with self._lock:
            now = time.monotonic()
            if self._holder is not None and self._holder != owner \
                    and now < self._expires_at:
                return False, self._holder
            self._holder = owner
            self._expires_at = now + self._ttl
            return True, owner

    def heartbeat(self, owner):
        with self._lock:
            if self._holder != owner:
                return False
            self._expires_at = time.monotonic() + self._ttl
            return True

    def release(self, owner):
        with self._lock:
            if self._holder != owner:
                return False
            self._holder = None
            self._expires_at = 0.0
            return True

    def held_by(self, owner):
        with self._lock:
            return self._holder == owner and time.monotonic() < self._expires_at

    @property
    def holder(self):
        with self._lock:
            if self._holder is not None and time.monotonic() < self._expires_at:
                return self._holder
            return None

    @property
    def remaining_s(self):
        with self._lock:
            return max(0.0, self._expires_at - time.monotonic())
