"""Playwright browser manager: one persistent Chromium profile per platform,
automatic restart after crashes, and a per-platform politeness delay.

The browser identifies as a normal Chromium; no fingerprint spoofing, no stealth
plugins, no proxy rotation."""
import logging
import re
import socket
import time
from pathlib import Path

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from .errors import AccessBlocked, TransientError

log = logging.getLogger(__name__)


def wait_for_network(timeout_s=30, interval_s=2, host="www.google.com", port=443):
    """Block briefly until outbound network looks reachable.

    On Windows, Chromium's network-state detector can latch "offline" for the
    rest of the process's life if launched before the network stack is ready
    right after boot (the supervisor/worker start within ~1 minute of a
    Scheduled Task logon trigger). A few seconds here avoids hours of
    ERR_INTERNET_DISCONNECTED that a mid-run retry can't fix.
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            socket.create_connection((host, port), timeout=3).close()
            return True
        except OSError:
            time.sleep(interval_s)
    log.warning("network still unreachable after %ss; launching browser anyway", timeout_s)
    return False

BLOCK_TEXT = re.compile(
    r"blocked by network security|verify you are human|our systems have detected unusual traffic|"
    r"are you a robot|complete the captcha|too many requests|you have been temporarily blocked", re.I)
LOGIN_URL = re.compile(r"/(accounts/)?login|/i/flow/login|/signin|checkpoint|/challenge/|/accounts/suspended", re.I)


class Browser:
    def __init__(self, platform, cfg):
        self.platform = platform
        self.cfg = cfg
        self.profile_dir = Path(cfg.path("state_dir")) / "browser" / platform
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        pc = cfg.platform(platform)
        self.headless = pc.get("headless", cfg.get("browser", "headless", default=True))
        # Platforms whose session comes from `socialwatch login` use the installed Chrome,
        # so the profile written by that normal Chrome window can be read.
        self.channel = pc.get("channel")
        self.timeout_ms = int(cfg.get("browser", "nav_timeout_s", default=45)) * 1000
        self.min_delay = float(cfg.platform(platform).get("min_delay_s")
                               or cfg.get("browser", "min_delay_s", default=6))
        self._pw = None
        self._ctx = None
        self._last_nav = 0.0

    @property
    def name(self):
        return f"{self.channel or 'chromium'} (playwright, {'headless' if self.headless else 'headed'})"

    def start(self):
        if self._ctx is not None:
            return
        wait_for_network()
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            str(self.profile_dir), headless=self.headless, locale="en-US", channel=self.channel,
            viewport={"width": 1366, "height": 900})
        self._ctx.set_default_timeout(self.timeout_ms)
        log.info("[%s] browser started (profile %s)", self.platform, self.profile_dir)

    def restart(self):
        log.warning("[%s] restarting browser", self.platform)
        self.close()
        time.sleep(2)
        self.start()

    def close(self):
        for obj, meth in ((self._ctx, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    getattr(obj, meth)()
                except Exception:
                    pass
        self._ctx = self._pw = None

    def _polite_wait(self):
        wait = self.min_delay - (time.time() - self._last_nav)
        if wait > 0:
            time.sleep(wait)
        self._last_nav = time.time()

    def open(self, url, wait_for=None, settle_s=2.0):
        """Open url in a fresh tab and return the page. Raises TransientError /
        AccessBlocked. Caller must close the page."""
        self.start()
        self._polite_wait()
        try:
            page = self._ctx.new_page()
        except PWError as e:
            # Context died (browser crash): restart once, then let the caller retry.
            self.restart()
            raise TransientError(f"browser context unusable: {e}") from e
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            if wait_for:
                try:
                    page.wait_for_selector(wait_for, timeout=min(self.timeout_ms, 20000))
                except PWTimeout:
                    pass  # adapter decides whether missing elements mean a layout change
            time.sleep(settle_s)
            self.check_access(page, resp)
            return page
        except (AccessBlocked, TransientError):
            page.close()
            raise
        except PWTimeout as e:
            page.close()
            raise TransientError(f"timeout loading {url}") from e
        except PWError as e:
            page.close()
            msg = str(e)
            if "Target" in msg and "closed" in msg:
                self.restart()
            raise TransientError(f"browser error loading {url}: {msg[:300]}") from e

    def check_access(self, page, resp):
        status = resp.status if resp else None
        if LOGIN_URL.search(page.url):
            raise AccessBlocked(f"redirected to login page ({page.url[:120]})")
        if status in (401, 403, 451):
            raise AccessBlocked(f"HTTP {status}")
        if status == 429:
            raise AccessBlocked("HTTP 429 rate limited")
        if status is not None and status >= 500:
            raise TransientError(f"HTTP {status}")
        try:
            body = page.inner_text("body", timeout=5000)[:5000]
        except Exception:
            body = ""
        if BLOCK_TEXT.search(body):
            raise AccessBlocked(f"block page: {BLOCK_TEXT.search(body).group(0)}")

    def evaluate(self, page, js):
        try:
            return page.evaluate(js)
        except PWError as e:
            raise TransientError(f"evaluate failed: {e}") from e
