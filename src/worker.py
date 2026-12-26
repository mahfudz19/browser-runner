import queue
import threading
import time
from typing import Any, Callable
from playwright.sync_api import sync_playwright

SESSION_TTL = 600.0  # detik idle sebelum context ditutup

_task_queue: queue.Queue = queue.Queue()
_started = False


def _cleanup_expired(sessions: dict):
    now = time.monotonic()
    expired = [sid for sid, s in sessions.items() if now - s["last_active"] > SESSION_TTL]
    for sid in expired:
        try:
            sessions.pop(sid)["context"].close()
        except Exception:
            pass


def _worker_loop(launch_fn: Callable):
    sessions: dict[str, dict] = {}
    with sync_playwright() as p:
        browser = launch_fn(p)
        while True:
            _cleanup_expired(sessions)
            try:
                fn, data, reply_q, with_sessions = _task_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                if not browser.is_connected():
                    sessions.clear()
                    browser = launch_fn(p)
                res = fn(browser, sessions, data) if with_sessions else fn(browser, data)
                reply_q.put(res)
            except Exception as e:
                reply_q.put((500, {"ok": False, "message": str(e)}))
            finally:
                _task_queue.task_done()


def start_worker(launch_fn: Callable):
    global _started
    if _started:
        return
    threading.Thread(target=_worker_loop, args=(launch_fn,), daemon=True).start()
    _started = True


def submit(
    fn: Callable[..., tuple[int, dict]],
    data: dict,
    timeout: float = 60.0,
    with_sessions: bool = False,
) -> tuple[int, dict]:
    reply_q: queue.Queue = queue.Queue(maxsize=1)
    _task_queue.put((fn, data, reply_q, with_sessions))
    try:
        return reply_q.get(timeout=timeout)
    except queue.Empty:
        return 504, {"ok": False, "message": "Worker timeout"}