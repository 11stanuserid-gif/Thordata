"""Offline end-to-end test for the claim flow (no Telegram needed)."""
import base64
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FAIL_REGISTER = {"value": False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(length)
        if self.path == "/solve":
            self._send(200, {"status": "success", "token": "CF_TEST_TOKEN"})
            return
        if self.path == "/v1/proxy":
            try:
                req = json.loads(raw)
            except Exception:
                req = {}
            target = req.get("url", "")
            if "/user/register" in target and FAIL_REGISTER["value"]:
                self._send(200, {"status": 200,
                                "body": json.dumps({"code": 1, "msg": "register rejected"})})
            elif "/user/send_email_code" in target:
                self._send(200, {"status": 200, "body": json.dumps({"code": 0})})
            elif "/user/login" in target:
                self._send(200, {"status": 200,
                                "body": json.dumps({"data": {"token": "JWT_TEST"}})})
            elif "/proxy-users/create-user" in target:
                self._send(200, {"status": 200,
                                "body": json.dumps({"data": {"username": "proxyu1",
                                                           "password": "proxypass1"}})})
            else:
                self._send(200, {"status": 200, "body": json.dumps({"code": 0})})
            return
        self._send(404, {"error": "not found"})

    def do_GET(self):
        if self.path.startswith("/api/email"):
            self._send(200, {"email": "user@example.com"})
            return
        if self.path.startswith("/api/messages"):
            self._send(200, {"messages": [{"text": "Your OTP is 123456"}]})
            return
        self._send(404, {"error": "not found"})


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    import storage
    import service

    cfg = json.load(open("config.json", encoding="utf-8"))
    s = json.loads(json.dumps(cfg["settings"]))
    s["solver"]["frontdoor_base_url"] = f"http://127.0.0.1:{port}"
    s["solver"]["arkose_base_url"] = f"http://127.0.0.1:{port}"
    s["email_api"]["base_url"] = f"http://127.0.0.1:{port}"
    s["email_api"]["api_key"] = "test"
    s["claim_cost_points"] = 1

    path = tempfile.mktemp(suffix=".json")
    st = storage.Store(path, s)

    u = st.user(111, "tester", "Test")
    st.add_point(111, 1, "test")
    res = service.claim(st, s, 111, "IN", "Delhi")
    assert res["status"] == "ok", res
    assert st.points(111) == 0
    c = st.get_claim(res["claim_id"])
    assert c["status"] == "completed"
    assert c["account"]["proxy_user"] == "proxyu1"
    print("PASS claim ok:", res["email"], res["proxy_url"])

    FAIL_REGISTER["value"] = True
    u2 = st.user(222, "tester2", "Test2")
    st.add_point(222, 1, "test")
    res2 = service.claim(st, s, 222, "IN", "Mumbai")
    assert res2["status"] == "fail", res2
    assert st.points(222) == 1, st.points(222)
    print("PASS fail refund:", res2["step"], res2["error"])

    code = st.user(111, "tester", "Test")["referral_code"]
    st.user(333, "ref", "Ref")
    assert st.set_referrer(333, code, 111)
    assert st.points(111) == 1, st.points(111)
    assert st.get_user(333).get("referred_by") == "111"
    print("PASS referral: referrer points", st.points(111))

    st.user(444, "four", "Four")
    res4 = service.claim(st, s, 444, "IN", "Goa")
    assert res4["status"] == "fail"
    assert st.points(444) == 0
    print("PASS insufficient points")

    os.unlink(path)
    server.shutdown()
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()