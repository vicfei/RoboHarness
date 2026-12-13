"""HTTP 层（§4.1）：POST /rpc、GET /events（SSE）、静态文件、healthz。

线程化 HTTP；会话 cookie + X-RoboHarness-Client + Origin 同源三重校验。
静态根 = roboharness/web/static（P0 起网页与网关同进程交付）。
"""

from __future__ import annotations

import json
import mimetypes
import os
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .contract import CLIENT_HEADER, CLIENT_TYPE, CONTRACT_VERSION, \
    E_FORBIDDEN_ORIGIN, E_UNAUTHORIZED, RpcError
from .session import COOKIE_NAME

STATIC_DIR = os.path.join(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))), "web", "static")

STATIC_TYPES = {".html": "text/html; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".json": "application/json; charset=utf-8",
                ".svg": "image/svg+xml", ".png": "image/png",
                ".ico": "image/x-icon"}

MAX_BODY_BYTES = 65536


def _origin_ok(origin_header, host_header):
    """Origin 缺失（curl/同源表单）放行；存在则必须与 Host 同源（§4.2）。"""
    if not origin_header or not host_header:
        return True
    parsed = urlparse(origin_header)
    if parsed.hostname is None:
        return False
    host = host_header.split(":")[0]
    port = str(parsed.port or 80)
    origin_host = parsed.hostname
    if ":" in host_header and not host_header.startswith("["):  # Host 带端口
        host, host_port = host_header.split(":", 1)
        return origin_host == host and (parsed.port is None or port == host_port)
    return origin_host == host


class GatewayApp:
    """server.py 的装配点：handler 经由它触达会话/监督层/日志。"""

    def __init__(self, sessions, supervisor, journal, started_at=None):
        self.sessions = sessions
        self.supervisor = supervisor
        self.journal = journal
        self.started_at = started_at or time.time()

    def healthz(self):
        snap = self.supervisor.status_snapshot()
        return {"ok": True, "contract": CONTRACT_VERSION,
                "executor": self.supervisor._executor_kind,
                "state": snap["state"], "busy": snap["busy"],
                "uptime_s": round(time.time() - self.started_at, 1)}


class GatewayHandler(BaseHTTPRequestHandler):
    app = None            # 由 make_server 注入
    protocol_version = "HTTP/1.1"
    server_version = "RoboHarnessGateway/1"

    # ---- 基础设施 ----
    def log_message(self, fmt, *args):   # 不打 cookie；RPC 细节进 journal
        print("[http] %s %s" % (self.address_string(), fmt % args))

    def _send_json(self, status, obj, extra_headers=()):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra_headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _session_token(self):
        raw = self.headers.get("Cookie", "")
        try:
            cookie = SimpleCookie()
            cookie.load(raw)
            morsel = cookie.get(COOKIE_NAME)
            return morsel.value if morsel else None
        except Exception:
            return None

    # ---- POST /rpc ----
    def do_POST(self):
        if self.path.split("?")[0] != "/rpc":
            self._send_json(404, {"error": "not found"})
            return
        client = self.headers.get(CLIENT_HEADER, "")
        if client != CLIENT_TYPE:
            self._rpc_error(None, RpcError(E_FORBIDDEN_ORIGIN,
                                           "缺少/非法 %s 头" % CLIENT_HEADER), 403)
            return
        if not _origin_ok(self.headers.get("Origin"), self.headers.get("Host")):
            self._rpc_error(None, RpcError(E_FORBIDDEN_ORIGIN, "Origin 与 Host 不同源"), 403)
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY_BYTES:
            self._rpc_error(None, RpcError(-32600, "请求体为空或超限"), 200)
            return
        body = self.rfile.read(length)
        try:
            msg = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._rpc_error(None, RpcError(-32700, "JSON 解析失败"), 200)
            return
        if not isinstance(msg, dict) or "method" not in msg:
            self._rpc_error(None, RpcError(-32600, "非法请求对象"), 200)
            return
        msg_id = msg.get("id")
        method, params = msg.get("method"), msg.get("params", {})
        app = self.app
        token = self._session_token()

        started = time.monotonic()
        try:
            if method == "session.pair":
                result, headers = self._do_pair(params)
                self._send_json(200, self._result(msg_id, result), headers)
                self._log_rpc(method, True, None, started)
                return
            session_id = app.sessions.lookup(token)
            if session_id is None:
                self._rpc_error(msg_id, RpcError(E_UNAUTHORIZED, "没有有效会话"), 401)
                return
            if method == "session.close":
                app.sessions.close(token)
                self._send_json(200, self._result(msg_id, {"closed": True}))
                self._log_rpc(method, True, None, started)
                return
            result = app.supervisor.dispatch(session_id, method, params)
        except RpcError as e:
            status = 401 if e.code == E_UNAUTHORIZED else 200
            self._rpc_error(msg_id, e, status)
            self._log_rpc(method, False, e.code, started)
            return
        except Exception as e:  # noqa: BLE001 —— 内部错误也要按合同回包
            self._rpc_error(msg_id, RpcError(-32603, "内部错误：%s" % e), 200)
            self._log_rpc(method, False, -32603, started)
            return
        self._send_json(200, self._result(msg_id, result))
        self._log_rpc(method, True, None, started)

    def _do_pair(self, params):
        from .contract import validate_pair_params
        from .session import PairLockoutError
        app = self.app
        try:
            code = validate_pair_params(params)
        except RpcError as e:
            raise e
        source = self.client_address[0]
        try:
            paired = app.sessions.pair(code, source)
        except PairLockoutError as e:
            raise RpcError(-32000, str(e))
        if paired is None:
            # 不用 -32001：那会带 HTTP 401，被客户端当作会话失效处理
            raise RpcError(-32000, "配对码错误")
        token, _sid = paired
        return {"paired": True, "contract": CONTRACT_VERSION}, \
            [("Set-Cookie", app.sessions.cookie_header(token))]

    def _result(self, msg_id, result):
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _rpc_error(self, msg_id, err, status):
        self._send_json(status, {"jsonrpc": "2.0", "id": msg_id,
                                 "error": err.payload()})

    def _log_rpc(self, method, ok, code, started):
        try:
            self.app.journal.rpc(method, ok, code,
                                 (time.monotonic() - started) * 1000.0,
                                 self.app.supervisor.status_snapshot()["state"])
        except Exception:
            pass

    # ---- GET：events / healthz / 静态 ----
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/events":
            self._handle_events()
        elif path == "/healthz":
            self._send_json(200, self.app.healthz())
        else:
            self._serve_static(path)

    def _handle_events(self):
        session_id = self.app.sessions.lookup(self._session_token())
        if session_id is None:
            self._send_json(401, {"error": "unauthorized"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        sup = self.app.supervisor
        last_rev, last_event = None, 0
        tick = 0
        try:
            while True:
                snap = sup.status_snapshot()
                if snap["rev"] != last_rev:
                    self._sse("status", snap)
                    last_rev = snap["rev"]
                for ev in sup.events_after(last_event):
                    self._sse("event", ev)
                    last_event = ev["seq"]
                if tick % 2 == 0:      # 每 500 ms 一次 telemetry（§4.5）
                    self._sse("telemetry", sup.telemetry_snapshot())
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                time.sleep(0.25)
                tick += 1
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _sse(self, event, data):
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        self.wfile.write(("event: %s\ndata: %s\n\n" % (event, payload)).encode("utf-8"))

    def _serve_static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not target.startswith(os.path.abspath(STATIC_DIR) + os.sep) \
                and target != os.path.abspath(STATIC_DIR):
            self._send_json(403, {"error": "forbidden"})
            return
        if not os.path.isfile(target):
            self._send_json(404, {"error": "not found"})
            return
        ext = os.path.splitext(target)[1].lower()
        ctype = STATIC_TYPES.get(ext) or mimetypes.guess_type(target)[0] \
            or "application/octet-stream"
        with open(target, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


def make_server(app, bind, port):
    handler = type("BoundGatewayHandler", (GatewayHandler,), {"app": app})
    httpd = ThreadingHTTPServer((bind, port), handler)
    httpd.daemon_threads = True
    return httpd
