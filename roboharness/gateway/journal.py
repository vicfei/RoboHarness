"""JSONL 运行日志（§7）：RPC / 状态迁移 / 新读数三类；配对码与 cookie 不落盘。"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from datetime import datetime


class Journal:
    """每条记录 {"t": iso, "kind": ...}；写盘 + 内存镜像（journal.tail 用）。"""

    def __init__(self, directory, mirror_size=1000):
        self._dir = directory
        os.makedirs(directory, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._path = os.path.join(directory, "gateway-%s.jsonl" % stamp)
        self._mirror = deque(maxlen=mirror_size)
        self._lock = threading.Lock()
        self._f = open(self._path, "a", encoding="utf-8", buffering=1)

    @property
    def path(self):
        return self._path

    @property
    def directory(self):
        return self._dir

    def write_pairing_hint(self, code, bind, port):
        """配对码只写独立提示文件（§4.2），绝不进 JSONL。"""
        hint = os.path.join(self._dir, "pairing-code.txt")
        with open(hint, "w", encoding="utf-8") as f:
            f.write("pairing code: %s\nbind: %s:%d\ngenerated: %s\n"
                    % (code, bind, port, datetime.now().isoformat(timespec="seconds")))
        return hint

    def _append(self, record):
        record = dict(record)
        record["t"] = datetime.now().isoformat(timespec="milliseconds")
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            self._f.write(line + "\n")
            self._mirror.append(record)

    def rpc(self, method, ok, error_code, duration_ms, state_after):
        self._append({"kind": "rpc", "method": method, "ok": ok,
                      "error": error_code, "duration_ms": round(duration_ms, 1),
                      "state_after": state_after})

    def transition(self, old, new, reason):
        self._append({"kind": "transition", "from": old, "to": new, "reason": reason})

    def reading(self, state_dict):
        self._append({"kind": "reading", "state": state_dict})

    def event(self, kind, text):
        self._append({"kind": "event", "event": kind, "text": text})

    def tail(self, n=50):
        with self._lock:
            items = list(self._mirror)
        return items[-max(0, int(n)):]

    def close(self):
        with self._lock:
            try:
                self._f.close()
            except Exception:
                pass
