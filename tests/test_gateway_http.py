"""HTTP 层与日志层测试（§11「HTTP」「日志」行）：真服务器 + http.client。

覆盖：无会话 401、缺客户端头/跨源 403、cookie 标志（HttpOnly/SameSite=Strict）、
SSE 事件格式、healthz、配对限速、journal 每 RPC 有记录且搜不到配对码。
"""

import http.client
import json
import re
import socket
import tempfile
import threading
import time
import unittest

from roboharness.gateway.fake import FakeArm
from roboharness.gateway.journal import Journal
from roboharness.gateway.lease import LeaseAuthority
from roboharness.gateway.server import GatewayApp, make_server
from roboharness.gateway.session import SessionManager
from roboharness.gateway.supervisor import Supervisor


class HTTPCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="rh-http-test-")
        self.journal = Journal(self.dir)
        self.sessions = SessionManager()
        self.sup = Supervisor(FakeArm(), self.journal, LeaseAuthority(),
                              telemetry_poll_s=3600)
        self.app = GatewayApp(self.sessions, self.sup, self.journal)
        self.httpd = make_server(self.app, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.sup.start()
        self.cookie = None

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.sup.stop()
        self.journal.close()

    def _post(self, method, params=None, cookie=None, headers=None,
              origin=None, client_header="web", raw_body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = raw_body if raw_body is not None else json.dumps(
            {"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}})
        h = {"Content-Type": "application/json"}
        if client_header is not None:
            h["X-RoboHarness-Client"] = client_header
        if origin is not None:
            h["Origin"] = origin
        if cookie:
            h["Cookie"] = cookie
        h.update(headers or {})
        conn.request("POST", "/rpc", body=body, headers=h)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8")
        set_cookie = resp.getheader("Set-Cookie") or ""
        conn.close()
        try:
            parsed = json.loads(data)
        except ValueError:
            parsed = None
        return resp.status, set_cookie, parsed

    def _pair(self):
        status, set_cookie, body = self._post(
            "session.pair", {"code": self.sessions.pairing_code})
        assert status == 200 and body["result"]["paired"], body
        self.cookie = set_cookie.split(";")[0]
        return set_cookie

    def _ready(self):
        self._pair()
        self._post("lease.acquire", cookie=self.cookie)
        self._post("robot.prepare", cookie=self.cookie)


class TestAuth(HTTPCase):
    def test_pair_sets_strict_cookie(self):
        set_cookie = self._pair()
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertIn("rh_session=", set_cookie)

    def test_wrong_code_rejected_and_ratelimited(self):
        for _ in range(5):
            status, _, body = self._post("session.pair", {"code": "000000"})
            self.assertEqual(body["error"]["code"], -32000)   # 错码≠会话失效（非 401）
            self.assertEqual(status, 200)
        status, _, body = self._post("session.pair", {"code": "000000"})
        self.assertEqual(body["error"]["code"], -32000)   # 锁定
        # 正确码在锁定期内同样被拒
        status, _, body = self._post(
            "session.pair", {"code": self.sessions.pairing_code})
        self.assertNotEqual(body.get("result", {}).get("paired"), True)

    def test_no_session_401(self):
        status, _, body = self._post("capabilities.get")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], -32001)

    def test_missing_client_header_403(self):
        status, _, body = self._post("capabilities.get", client_header=None)
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], -32002)

    def test_cross_origin_403(self):
        self._pair()
        status, _, body = self._post("capabilities.get", cookie=self.cookie,
                                     origin="http://evil.example")
        self.assertEqual(status, 403)

    def test_matching_origin_allowed(self):
        self._pair()
        status, _, body = self._post(
            "capabilities.get", cookie=self.cookie,
            origin="http://127.0.0.1:%d" % self.port)
        self.assertEqual(status, 200)

    def test_bad_json_32700(self):
        status, _, body = self._post(None, raw_body="{not json")
        self.assertEqual(body["error"]["code"], -32700)

    def test_unknown_method_32601(self):
        self._pair()
        status, _, body = self._post("robot.dance", cookie=self.cookie)
        self.assertEqual(body["error"]["code"], -32601)


class TestSSEAndStatic(HTTPCase):
    def test_healthz(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/healthz")
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["contract"], "roboharness.web/1")
        self.assertEqual(body["executor"], "fake")
        self.assertEqual(body["state"], "UNPREPARED")

    def test_static_index_served(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        ctype = resp.getheader("Content-Type")
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("app.js", body)

    def test_static_traversal_blocked(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/../gateway/server.py")
        resp = conn.getresponse()
        conn.close()
        self.assertEqual(resp.status, 403)

    def test_sse_stream_and_401(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/events")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 401)
        conn.close()

        self._ready()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=8)
        sock.sendall(("GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: %s\r\n"
                      "Connection: close\r\n\r\n" % self.cookie).encode())
        buf = b""
        seen = {"telemetry": 0, "status": 0, "http200": False}
        deadline = time.time() + 6
        sock.settimeout(1.0)
        while time.time() < deadline and (seen["telemetry"] < 2 or not seen["http200"]):
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
            text = buf.decode("utf-8", "replace")
            if "200" in text.split("\r\n")[0]:
                seen["http200"] = True
            # 剥掉 HTTP 头（\r\n\r\n 分隔），再按 SSE 块分隔（\n\n）解析
            body = text.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in text else ""
            for block in body.split("\n\n"):
                if block.startswith("event: telemetry"):
                    seen["telemetry"] += 1
                elif block.startswith("event: status"):
                    seen["status"] += 1
        sock.close()
        self.assertTrue(seen["http200"], buf[:200])
        self.assertIn(b"text/event-stream", buf)
        self.assertGreaterEqual(seen["telemetry"], 2, buf[:400])
        self.assertGreaterEqual(seen["status"], 1, buf[:400])
        # telemetry 载荷字段齐全（§4.5）
        m = re.search(rb"event: telemetry\ndata: (.*)\n", buf)
        payload = json.loads(m.group(1))
        for key in ("seq", "age_ms", "busy", "joints", "currents_a", "tool"):
            self.assertIn(key, payload)


class TestJournal(HTTPCase):
    def test_every_rpc_logged_and_no_pairing_code(self):
        self._ready()
        self._post("motion.joint", {"name": "joint1", "rad": 0.10},
                   cookie=self.cookie)
        time.sleep(0.1)
        entries = self.journal.tail(100)
        rpcs = [e for e in entries if e["kind"] == "rpc"]
        methods = {e["method"] for e in rpcs}
        self.assertIn("session.pair", methods)
        self.assertIn("lease.acquire", methods)
        self.assertIn("robot.prepare", methods)
        self.assertIn("motion.joint", methods)
        for e in rpcs:
            self.assertIn("duration_ms", e)
            self.assertIn("state_after", e)
        transitions = [e for e in entries if e["kind"] == "transition"]
        self.assertTrue(any(t["from"] == "UNPREPARED" and t["to"] == "READY"
                            for t in transitions))
        with open(self.journal.path, encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(self.sessions.pairing_code, raw)
        self.assertNotIn(self.cookie.split("=")[1], raw)

    def test_tail_n(self):
        self._pair()
        result = self._post("journal.tail", {"n": 2}, cookie=self.cookie)[2]
        self.assertLessEqual(len(result["result"]["entries"]), 2)


if __name__ == "__main__":
    unittest.main()
