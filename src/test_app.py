import io
from contextlib import redirect_stdout
import base64
import time
import worker
import json
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

import app
from tasks import launch_browser
from worker import start_worker


class _MockTarget(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/login":
            body = (
                b"<html><body style='margin:0'>"
                b"<input id='u' style='position:absolute;left:10px;top:10px;width:200px;height:30px'>"
                b"<button id='btn' style='position:absolute;left:10px;top:60px;width:100px;height:30px' "
                b"onclick=\"document.cookie='li_at=tok123;path=/';document.cookie='JSESSIONID=js456;path=/'\">Go</button>"
                b"</body></html>"
            )
        elif self.path == "/slider":
            body = (
                b"<html><body style='margin:0'>"
                b"<div id='knob' style='position:absolute;left:10px;top:10px;width:40px;height:40px;background:red'></div>"
                b"<script>"
                b"let down=false;"
                b"document.addEventListener('mousedown',e=>{if(e.target.id==='knob')down=true;});"
                b"document.addEventListener('mousemove',e=>{if(down)knob.style.left=(e.clientX-20)+'px';});"
                b"document.addEventListener('mouseup',e=>{if(down&&e.clientX>150){document.cookie='SPC_EC=ok;path=/';}down=false;});"
                b"</script></body></html>"
            )
        elif self.path == "/scroll":
            cookie_hdr = self.headers.get("Cookie", "")
            body = (
                f"<html><body style='height:3000px;margin:0'>"
                f"<div id='ck'>{cookie_hdr}</div><div id='pos'>0</div>"
                f"<script>window.addEventListener('scroll',()=>{{pos.textContent=Math.round(window.scrollY);}});</script>"
                f"</body></html>"
            ).encode()
        elif self.path == "/checkpoint":
            body = (
                b"<html><body style='margin:0'>"
                b"<button style='position:absolute;left:10px;top:10px;width:100px;height:40px' "
                b"onclick=\"document.cookie='SPC_EC=refreshed;path=/'\">Verify</button>"
                b"</body></html>"
            )
        else:
            body = b"<html><body><h1 id='ok'>Hello</h1></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestStage1(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.API_KEY = "test-secret"
        start_worker(launch_browser)

        cls.target = HTTPServer(("127.0.0.1", 0), _MockTarget)
        cls.target_url = f"http://127.0.0.1:{cls.target.server_address[1]}/"
        threading.Thread(target=cls.target.serve_forever, daemon=True).start()

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.target.shutdown()

    def _post(self, path: str, data: dict, key: str = "test-secret"):
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-Api-Key": key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_health(self):
        with urllib.request.urlopen(f"{self.base}/health") as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.read()), {"ok": True})

    def test_unauthorized(self):
        status, _ = self._post("/scrape", {"url": self.target_url}, key="wrong")
        self.assertEqual(status, 401)

    def test_concurrent_scrape(self):
        def run(_):
            return self._post("/scrape", {"url": self.target_url, "wait_selector": "#ok"})

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(run, range(3)))

        for status, body in results:
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            self.assertIn("Hello", body["html"])


class TestStage2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.API_KEY = "test-secret"
        start_worker(launch_browser)

        cls.target = HTTPServer(("127.0.0.1", 0), _MockTarget)
        cls.target_base = f"http://127.0.0.1:{cls.target.server_address[1]}"
        threading.Thread(target=cls.target.serve_forever, daemon=True).start()

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.target.shutdown()

    def _post(self, path: str, data: dict):
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-Api-Key": "test-secret"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_login_relay_and_cleanup(self):
        st, body = self._post("/sessions/start", {
            "url": f"{self.target_base}/login",
            "target_cookies": ["li_at", "JSESSIONID"],
        })
        self.assertEqual(st, 200)
        self.assertFalse(body["done"])
        self.assertTrue(base64.b64decode(body["screenshot_b64"]).startswith(b"\xff\xd8"))
        sid = body["session_id"]

        st, body = self._post(f"/sessions/{sid}/action", {"type": "type", "x": 50, "y": 25, "text": "user"})
        self.assertEqual(st, 200)
        self.assertFalse(body["done"])

        st, body = self._post(f"/sessions/{sid}/action", {"type": "click", "x": 50, "y": 75})
        self.assertEqual(st, 200)
        self.assertTrue(body["done"])
        self.assertEqual(body["cookies"], {"li_at": "tok123", "JSESSIONID": "js456"})

        # Sesi sudah ditutup → request ulang harus 404
        st, _ = self._post(f"/sessions/{sid}/action", {"type": "click", "x": 10, "y": 10})
        self.assertEqual(st, 404)

    def test_pointer_trace_slider(self):
        st, body = self._post("/sessions/start", {
            "url": f"{self.target_base}/slider",
            "target_cookies": ["SPC_EC"],
        })
        sid = body["session_id"]
        st, body = self._post(f"/sessions/{sid}/action", {
            "type": "pointer_trace",
            "points": [{"x": 30, "y": 30}, {"x": 100, "y": 30}, {"x": 180, "y": 30}],
        })
        self.assertEqual(st, 200)
        self.assertTrue(body["done"])
        self.assertEqual(body["cookies"], {"SPC_EC": "ok"})

    def test_session_ttl_expired(self):
        old_ttl = worker.SESSION_TTL
        worker.SESSION_TTL = 0.2
        try:
            st, body = self._post("/sessions/start", {
                "url": f"{self.target_base}/login",
                "target_cookies": ["li_at"],
            })
            sid = body["session_id"]
            time.sleep(1.4)
            st, _ = self._post(f"/sessions/{sid}/action", {"type": "click", "x": 10, "y": 10})
            self.assertEqual(st, 404)
        finally:
            worker.SESSION_TTL = old_ttl


class TestStage3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.API_KEY = "test-secret"
        start_worker(launch_browser)

        cls.target = HTTPServer(("127.0.0.1", 0), _MockTarget)
        cls.target_base = f"http://127.0.0.1:{cls.target.server_address[1]}"
        threading.Thread(target=cls.target.serve_forever, daemon=True).start()

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.target.shutdown()

    def _post(self, path: str, data: dict):
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-Api-Key": "test-secret"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())

    def test_scrape_dict_cookies_and_scroll(self):
        st, body = self._post("/scrape", {
            "url": f"{self.target_base}/scroll",
            "cookies": {"SPC_EC": "abc123"},
            "scroll_steps": 2,
        })
        self.assertEqual(st, 200)
        self.assertFalse(body["needs_verification"])
        self.assertIn("SPC_EC=abc123", body["html"])
        self.assertNotIn("<div id='pos'>0</div>", body["html"])

    def test_phase3_checkpoint_reauth(self):
        st, body = self._post("/scrape", {"url": f"{self.target_base}/checkpoint"})
        self.assertEqual(st, 200)
        self.assertTrue(body["needs_verification"])

        # Lanjut Fase 1 dengan final_url + cookies lama
        st, sess = self._post("/sessions/start", {
            "url": body["final_url"],
            "cookies": {"OLD_CK": "1"},
            "target_cookies": ["SPC_EC"],
        })
        self.assertFalse(sess["done"])
        st, res = self._post(f"/sessions/{sess['session_id']}/action", {"type": "click", "x": 50, "y": 30})
        self.assertTrue(res["done"])
        self.assertEqual(res["cookies"], {"SPC_EC": "refreshed"})


class TestStage4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.API_KEY = "test-secret"
        start_worker(launch_browser)

        cls.target = HTTPServer(("127.0.0.1", 0), _MockTarget)
        cls.target_base = f"http://127.0.0.1:{cls.target.server_address[1]}"
        threading.Thread(target=cls.target.serve_forever, daemon=True).start()

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.target.shutdown()

    def _post(self, path: str, data: dict):
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-Api-Key": "test-secret"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_invalid_action_payloads(self):
        st, _ = self._post("/sessions/not-exist/action", {"type": "click", "x": 10, "y": 10})
        self.assertEqual(st, 404)

        _, sess = self._post("/sessions/start", {
            "url": f"{self.target_base}/login",
            "target_cookies": ["li_at"],
        })
        sid = sess["session_id"]

        for bad in (
            {"type": "click"},
            {"type": "click", "x": "abc", "y": 10},
            {"type": "pointer_trace", "points": [{"x": 1, "y": 1}]},
            {"type": "unknown"},
        ):
            st, _ = self._post(f"/sessions/{sid}/action", bad)
            self.assertEqual(st, 400, f"Expected 400 for {bad}")

    def test_no_secret_leak_in_stdout(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            _, sess = self._post("/sessions/start", {
                "url": f"{self.target_base}/login",
                "cookies": {"SUPER_SECRET_CK": "ck_val_999"},
                "target_cookies": ["li_at"],
            })
            sid = sess["session_id"]
            self._post(f"/sessions/{sid}/action", {
                "type": "type",
                "x": 50,
                "y": 25,
                "text": "MyPassword123!",
            })
            self._post("/scrape", {
                "url": f"{self.target_base}/scroll",
                "cookies": {"SUPER_SECRET_CK": "ck_val_999"},
            })

        logs = buf.getvalue()
        self.assertNotIn("MyPassword123!", logs)
        self.assertNotIn("ck_val_999", logs)
        self.assertNotIn("SUPER_SECRET_CK", logs)


if __name__ == "__main__":
    unittest.main()