import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright, Playwright
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.environ.get("BROWSER_RUNNER_API_KEY", "")
PORT = int(os.environ.get("PORT", "8080"))
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def launch_browser(p: Playwright):
    return p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
    )


def handle_scrape(data: dict) -> tuple[int, dict]:
    url = data.get("url")
    if not url:
        return 400, {"ok": False, "status": 400, "final_url": "", "html": ""}

    cookies = data.get("cookies") or []
    wait_selector = data.get("wait_selector")
    timeout_ms = int(data.get("timeout_ms") or 30000)

    with sync_playwright() as p:
        browser = launch_browser(p)
        context = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 800})
        try:
            if cookies:
                context.add_cookies(cookies)
            page = context.new_page()
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            if wait_selector:
                page.wait_for_selector(wait_selector, timeout=timeout_ms)
            return 200, {
                "ok": True,
                "status": resp.status if resp else 200,
                "final_url": page.url,
                "html": page.content(),
            }
        finally:
            context.close()
            browser.close()


def handle_linkedin_apply(data: dict) -> tuple[int, dict]:
    apply_url = data.get("apply_url")
    cookies = data.get("cookies") or {}
    profile = data.get("profile") or {}
    dry_run = bool(data.get("dry_run", False))

    if not apply_url or not cookies.get("li_at"):
        return 400, {"ok": False, "result": "error", "questions": [], "message": "apply_url and li_at required"}

    li_cookies = [
        {"name": "li_at", "value": cookies["li_at"], "domain": ".linkedin.com", "path": "/"},
    ]
    if cookies.get("JSESSIONID"):
        li_cookies.append(
            {"name": "JSESSIONID", "value": cookies["JSESSIONID"], "domain": ".linkedin.com", "path": "/"}
        )

    with sync_playwright() as p:
        browser = launch_browser(p)
        context = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 800})
        try:
            context.add_cookies(li_cookies)
            page = context.new_page()
            page.goto(apply_url, wait_until="domcontentloaded", timeout=30000)

            if any(x in page.url for x in ("/login", "/uas/login", "/checkpoint", "/authwall")):
                return 200, {"ok": False, "result": "session_expired", "questions": [], "message": "LinkedIn session expired"}

            # Jika muncul tombol Sign in dan tidak ada nav akun login, berarti cookie tidak valid
            if page.locator("a[href*='/login'], a.nav__button-secondary:has-text('Sign in')").count() > 0 and page.locator(".global-nav__me").count() == 0:
                return 200, {"ok": False, "result": "session_expired", "questions": [], "message": "LinkedIn session expired"}

            easy_btn = page.locator("button.jobs-apply-button, button:has-text('Easy Apply')").first
            if easy_btn.count() == 0:
                return 200, {"ok": False, "result": "not_easy_apply", "questions": [], "message": "Easy Apply button not found"}

            easy_btn.click()
            modal = page.locator(".jobs-easy-apply-modal")
            modal.wait_for(state="visible", timeout=10000)

            # Isi field standar dari profile + deteksi pertanyaan wajib kosong
            field_map = {
                "phone": profile.get("phone"),
                "email": profile.get("email"),
                "first name": profile.get("first_name"),
                "last name": profile.get("last_name"),
            }
            for step in range(10):
                unanswered = []
                for inp in modal.locator("input[required], select[required], textarea[required]").all():
                    if inp.get_attribute("type") == "file":
                        if profile.get("resume_path"):
                            inp.set_input_files(profile["resume_path"])
                        continue
                    val = (inp.input_value() if inp.evaluate("el => el.tagName !== 'SELECT'") else inp.evaluate("el => el.value")) or ""
                    if val.strip():
                        continue
                    label = inp.evaluate(
                        "el => (document.querySelector(`label[for='${el.id}']`)?.innerText || el.getAttribute('aria-label') || el.name || '').trim()"
                    )
                    matched = next((v for k, v in field_map.items() if k in label.lower() and v), None)
                    if matched:
                        inp.fill(str(matched))
                    elif label:
                        unanswered.append(label)

                if unanswered:
                    return 200, {"ok": False, "result": "needs_input", "questions": unanswered, "message": "Missing required answers"}

                submit_btn = modal.locator("button[aria-label='Submit application'], button:has-text('Submit application')").first
                if submit_btn.count() > 0:
                    if dry_run:
                        return 200, {"ok": True, "result": "applied", "questions": [], "message": "dry_run: stopped before submit"}
                    submit_btn.click()
                    return 200, {"ok": True, "result": "applied", "questions": [], "message": "Application submitted"}

                next_btn = modal.locator("button[aria-label='Continue to next step'], button[aria-label='Review your application'], button:has-text('Next'), button:has-text('Review')").first
                if next_btn.count() == 0:
                    break
                next_btn.click()

            return 200, {"ok": False, "result": "error", "questions": [], "message": "Could not complete Easy Apply flow"}
        except PlaywrightTimeout as e:
            return 504, {"ok": False, "result": "error", "questions": [], "message": f"Timeout: {e}"}
        finally:
            context.close()
            browser.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Jangan log payload/cookie/header sensitif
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
            status, payload = handle_scrape(data)
            self._send(status, payload)
        elif self.path == "/tasks/linkedin-apply":
            status, payload = handle_linkedin_apply(data)
            self._send(status, payload)
        else:
            self._send(404, {"ok": False, "message": "Not found"})


if __name__ == "__main__":
    if not API_KEY:
        raise RuntimeError("BROWSER_RUNNER_API_KEY env var is required")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()