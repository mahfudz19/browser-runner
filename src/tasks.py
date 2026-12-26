import base64
import time
import uuid
from urllib.parse import urlparse
from playwright.sync_api import Browser, Playwright, TimeoutError as PlaywrightTimeout

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def launch_browser(p: Playwright) -> Browser:
    return p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
    )


def handle_scrape(browser: Browser, data: dict) -> tuple[int, dict]:
    url = data.get("url")
    if not url:
        return 400, {"ok": False, "status": 400, "final_url": "", "html": ""}

    cookies = _normalize_cookies(data.get("cookies"), url)
    wait_selector = data.get("wait_selector")
    scroll_steps = int(data.get("scroll_steps") or 0)
    timeout_ms = int(data.get("timeout_ms") or 30000)

    context = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 800})
    try:
        if cookies:
            context.add_cookies(cookies)
        page = context.new_page()
        resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        if wait_selector:
            page.wait_for_selector(wait_selector, timeout=timeout_ms)
        for _ in range(scroll_steps):
            page.evaluate("window.scrollBy(0, window.innerHeight)")
            page.wait_for_timeout(400)
        final_url = page.url
        return 200, {
            "ok": True,
            "status": resp.status if resp else 200,
            "final_url": final_url,
            "needs_verification": any(k in final_url.lower() for k in ("verify", "checkpoint")),
            "html": page.content(),
        }
    finally:
        context.close()


def handle_linkedin_apply(browser: Browser, data: dict) -> tuple[int, dict]:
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

    context = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 800})
    try:
        context.add_cookies(li_cookies)
        page = context.new_page()
        page.goto(apply_url, wait_until="domcontentloaded", timeout=30000)

        if any(x in page.url for x in ("/login", "/uas/login", "/checkpoint", "/authwall")):
            return 200, {"ok": False, "result": "session_expired", "questions": [], "message": "LinkedIn session expired"}

        if page.locator("a[href*='/login'], a.nav__button-secondary:has-text('Sign in')").count() > 0 and page.locator(".global-nav__me").count() == 0:
            return 200, {"ok": False, "result": "session_expired", "questions": [], "message": "LinkedIn session expired"}

        easy_btn = page.locator("button.jobs-apply-button, button:has-text('Easy Apply')").first
        if easy_btn.count() == 0:
            return 200, {"ok": False, "result": "not_easy_apply", "questions": [], "message": "Easy Apply button not found"}

        easy_btn.click()
        modal = page.locator(".jobs-easy-apply-modal")
        modal.wait_for(state="visible", timeout=10000)

        field_map = {
            "phone": profile.get("phone"),
            "email": profile.get("email"),
            "first name": profile.get("first_name"),
            "last name": profile.get("last_name"),
        }
        for _ in range(10):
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


def _normalize_cookies(cookies, url: str) -> list[dict]:
    if not cookies:
        return []
    if isinstance(cookies, list):
        return cookies
    host = urlparse(url).hostname or ""
    return [{"name": k, "value": str(v), "domain": host, "path": "/"} for k, v in cookies.items()]


def _extract_target_cookies(context, target_cookies: list[str]) -> dict[str, str] | None:
    if not target_cookies:
        return None
    jar = {c["name"]: c["value"] for c in context.cookies()}
    if all(name in jar and jar[name] for name in target_cookies):
        return {name: jar[name] for name in target_cookies}
    return None


def _screenshot_b64(page) -> str:
    raw = page.screenshot(type="jpeg", quality=75)
    return base64.b64encode(raw).decode("ascii")


def handle_session_start(browser: Browser, sessions: dict, data: dict) -> tuple[int, dict]:
    url = data.get("url")
    target_cookies = data.get("target_cookies") or []
    if not url or not target_cookies:
        return 400, {"ok": False, "message": "url and target_cookies required"}

    timeout_ms = int(data.get("timeout_ms") or 30000)
    cookies = _normalize_cookies(data.get("cookies"), url)

    context = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 800})
    try:
        if cookies:
            context.add_cookies(cookies)
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        page.wait_for_timeout(300)

        captured = _extract_target_cookies(context, target_cookies)
        if captured:
            context.close()
            return 200, {"ok": True, "done": True, "cookies": captured, "final_url": page.url}

        sid = uuid.uuid4().hex
        sessions[sid] = {
            "context": context,
            "page": page,
            "target_cookies": target_cookies,
            "last_active": time.monotonic(),
        }
        return 200, {
            "ok": True,
            "session_id": sid,
            "done": False,
            "screenshot_b64": _screenshot_b64(page),
            "final_url": page.url,
        }
    except Exception:
        context.close()
        raise


def handle_session_action(browser: Browser, sessions: dict, data: dict) -> tuple[int, dict]:
    sid = data.get("session_id", "")
    sess = sessions.get(sid)
    if not sess:
        return 404, {"ok": False, "message": "Session not found or expired"}

    page = sess["page"]
    context = sess["context"]
    action = data.get("type")

    try:
        if action == "click":
            page.mouse.click(float(data["x"]), float(data["y"]))
        elif action == "type":
            if "x" in data and "y" in data:
                page.mouse.click(float(data["x"]), float(data["y"]))
            page.keyboard.type(str(data.get("text", "")))
            if data.get("press_enter"):
                page.keyboard.press("Enter")
        elif action == "pointer_trace":
            pts = data.get("points") or []
            if len(pts) < 2:
                return 400, {"ok": False, "message": "pointer_trace requires at least 2 points"}
            page.mouse.move(float(pts[0]["x"]), float(pts[0]["y"]))
            page.mouse.down()
            for pt in pts[1:]:
                page.mouse.move(float(pt["x"]), float(pt["y"]), steps=3)
                page.wait_for_timeout(15)
            page.mouse.up()
        else:
            return 400, {"ok": False, "message": "Unsupported action type"}
    except (KeyError, TypeError, ValueError):
        return 400, {"ok": False, "message": "Invalid action coordinates"}
    except PlaywrightTimeout as e:
        return 504, {"ok": False, "message": f"Timeout: {e}"}


    page.wait_for_timeout(300)
    sess["last_active"] = time.monotonic()

    captured = _extract_target_cookies(context, sess["target_cookies"])
    if captured:
        sessions.pop(sid, None)
        context.close()
        return 200, {"ok": True, "done": True, "cookies": captured, "final_url": page.url}

    return 200, {
        "ok": True,
        "done": False,
        "screenshot_b64": _screenshot_b64(page),
        "final_url": page.url,
    }