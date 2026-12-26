import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dotenv import load_dotenv
from tasks import handle_linkedin_apply, handle_scrape, launch_browser
from worker import start_worker, submit

from tasks import (
    handle_linkedin_apply,
    handle_scrape,
    handle_session_action,
    handle_session_start,
    launch_browser,
)

load_dotenv()

API_KEY = os.environ.get("BROWSER_RUNNER_API_KEY", "")
PORT = int(os.environ.get("PORT", "8080"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        print(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}", flush=True)

    def _send(self, status: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if not API_KEY:
            return False
        provided = self.headers.get("X-Api-Key", "")
        return hmac.compare_digest(provided, API_KEY)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"ok": True})
        else:
            self._send(404, {"ok": False, "message": "Not found"})

    def do_POST(self):
        if not self._authorized():
            self._send(401, {"ok": False, "message": "Unauthorized"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"ok": False, "message": "Invalid JSON"})
            return

        if self.path == "/scrape":
            status, payload = submit(handle_scrape, data)
            self._send(status, payload)
        elif self.path == "/tasks/linkedin-apply":
            status, payload = submit(handle_linkedin_apply, data)
            self._send(status, payload)
        elif self.path == "/sessions/start":
            status, payload = submit(handle_session_start, data, with_sessions=True)
            self._send(status, payload)
        elif self.path.startswith("/sessions/") and self.path.endswith("/action"):
            parts = self.path.strip("/").split("/")
            if len(parts) != 3 or not parts[1]:
                self._send(404, {"ok": False, "message": "Not found"})
                return
            data["session_id"] = parts[1]
            status, payload = submit(handle_session_action, data, with_sessions=True)
            self._send(status, payload)
        else:
            self._send(404, {"ok": False, "message": "Not found"})


if __name__ == "__main__":
    if not API_KEY:
        raise RuntimeError("BROWSER_RUNNER_API_KEY env var is required")
    start_worker(launch_browser)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()