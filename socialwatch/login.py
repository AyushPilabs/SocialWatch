"""Login for platforms that show nothing to logged-out visitors (Instagram, X, Facebook).

    python -m socialwatch login instagram|x|facebook [--wait 900] [--manual]

--manual opens a normal Chrome window (no automation attached) where the person types
the login and completes the site's check; use it when an automated window's check fails.

Credentials come from state/credentials.toml (local file, written by the owner of the
accounts). socialwatch types them into the site's own login form in a visible Chrome
window and waits until the session cookie appears. The session is kept in the
collector's persistent browser profile (state/browser/<platform>).

If the site answers with a CAPTCHA, a code check or "was this you?", that step is left
to the person in the window; socialwatch never solves or skips it. When the collector
finds a session expired it tries the same automatic login once (headless); if the site
then asks for verification, the platform is paused as blocked with a note to run
`socialwatch login <platform>`.

Passwords are never logged or copied into data, exports or metadata.
"""
import logging
import os
import subprocess
import time
import tomllib
from pathlib import Path

from playwright.sync_api import sync_playwright

log = logging.getLogger(__name__)

SITES = {
    "instagram": {"url": "https://www.instagram.com/accounts/login/", "cookie": "sessionid",
                  "user": "input[name='username'], input[name='email']",
                  "pass": "input[name='password'], input[name='pass']"},
    "x": {"url": "https://x.com/i/flow/login", "cookie": "auth_token",
          "user": "input[name='username_or_email'], input[autocomplete~='username'], input[name='text']",
          "pass": "input[name='password']", "username_step": True,
          # "unusual activity" step: X asks the account's username/phone again
          "confirm": "input[data-testid='ocfEnterTextTextInput']"},
    "facebook": {"url": "https://www.facebook.com/login/", "cookie": "c_user",
                 "user": "input[name='email']", "pass": "input[name='pass']"},
}
# Pages that mean "a human has to do something" (CAPTCHA, code, identity check).
CHALLENGE_URL = ("challenge", "checkpoint", "recaptcha", "auth_platform", "two_factor", "/codeentry",
                 "account_access", "suspended")
CHALLENGE_TEXT = ("confirmation code", "enter the code", "security check", "verify your account",
                  "we sent a code", "check your email", "authenticate your account", "help us confirm",
                  "select all images", "prove you're human", "confirm it's you", "suspicious login")
# The site refuses logins for a while: treated as a block, not retried soon.
LIMITED = ("temporarily limited your login", "please wait a few minutes before you try again",
           "too many login attempts", "try again later")
WRONG_PASSWORD = ("password you entered is incorrect", "wrong password", "incorrect password",
                  "sorry, your password was incorrect", "the password that you've entered is incorrect")


def credentials(cfg, platform):
    path = Path(cfg.path("state_dir")) / "credentials.toml"
    if not path.exists():
        return None, None
    with open(path, "rb") as f:
        c = tomllib.load(f).get(platform, {})
    return c.get("username"), c.get("password")


def session_cookie(ctx, platform):
    name = SITES[platform]["cookie"]
    return next((c for c in ctx.cookies() if c["name"] == name and c.get("value")), None)


def _visible(page, sel):
    try:
        return page.locator(sel).first.is_visible(timeout=300)
    except Exception:
        return False


def page_state(page):
    """'limited' | 'challenge' | 'wrong_password' | None, from the current page."""
    url = page.url.lower()
    try:
        body = page.inner_text("body", timeout=2000).lower()[:6000]
    except Exception:
        body = ""
    if any(w in body for w in LIMITED):
        return "limited"
    if any(w in body for w in WRONG_PASSWORD):
        return "wrong_password"
    if any(c in url for c in CHALLENGE_URL) or any(t in body for t in CHALLENGE_TEXT):
        return "challenge"
    if any(f.url and "recaptcha" in f.url for f in page.frames):
        return "challenge"
    return None


def _submit(page):
    """Click the form's own Continue/Next/Log in button; fall back to Enter."""
    for name in ("Continue", "Next", "Log in"):
        btn = page.get_by_role("button", name=name, exact=True)
        try:
            for i in range(btn.count()):
                if btn.nth(i).is_visible() and btn.nth(i).is_enabled():
                    btn.nth(i).click()
                    return
        except Exception:
            pass
    page.keyboard.press("Enter")


def auto_login(ctx, platform, user, pwd, wait_s, interactive):
    """Fill the site's login form. Returns 'ok', 'challenge', 'limited',
    'wrong_password' or 'timeout'.
    interactive=True keeps waiting while a person completes a challenge in the window."""
    site = SITES[platform]
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(site["url"], wait_until="domcontentloaded", timeout=60000)
    done_user = done_pass = done_confirm = False
    deadline = time.time() + wait_s
    seen_challenge = False
    while time.time() < deadline:
        if session_cookie(ctx, platform) and page_state(page) != "challenge":
            time.sleep(3)  # let redirects finish so the profile is written
            return "ok"
        state = page_state(page)
        if state in ("wrong_password", "limited"):
            return state
        if state == "challenge":
            if not interactive:
                return "challenge"
            if not seen_challenge:
                seen_challenge = True
                print(f"{platform}: the site is asking for a verification step (CAPTCHA/code). "
                      f"Please complete it in the Chrome window; socialwatch will not.", flush=True)
            time.sleep(2)
            continue
        try:
            if not done_user and _visible(page, site["user"]):
                page.locator(site["user"]).first.fill(user)
                done_user = True
                # X asks for the username on its own step (its password field exists but is inert)
                if site.get("username_step") or not _visible(page, site["pass"]):
                    _submit(page)
                    time.sleep(3)
                    continue
            elif not done_confirm and site.get("confirm") and _visible(page, site["confirm"]):
                page.locator(site["confirm"]).first.fill(user)
                _submit(page)
                done_confirm = True
            if not done_pass and _visible(page, site["pass"]):
                page.locator(site["pass"]).first.fill(pwd)
                _submit(page)
                done_pass = True
        except Exception:
            pass  # the page is navigating; try again
        time.sleep(1.5)
    return "challenge" if seen_challenge else "timeout"


def open_context(pw, cfg, platform, headless):
    profile = Path(cfg.path("state_dir")) / "browser" / platform
    profile.mkdir(parents=True, exist_ok=True)
    return pw.chromium.launch_persistent_context(str(profile), channel="chrome", headless=headless,
                                                 locale="en-US", viewport={"width": 1280, "height": 860})


CHROME_PATHS = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")]


def manual_login(cfg, platform, wait_s):
    """Plain Chrome, no automation attached, on the collector's profile. The person types
    the login and completes the site's check, then closes the window."""
    chrome = next((p for p in CHROME_PATHS if os.path.exists(p)), None)
    if not chrome:
        raise SystemExit("Google Chrome is not installed")
    profile = Path(cfg.path("state_dir")) / "browser" / platform
    profile.mkdir(parents=True, exist_ok=True)
    print(f"{platform}: a normal Chrome window is opening. Log in, complete the site's check, "
          f"then CLOSE the window (waiting up to {wait_s}s).", flush=True)
    proc = subprocess.Popen([chrome, f"--user-data-dir={profile}", "--no-first-run",
                             "--no-default-browser-check", SITES[platform]["url"]])
    try:
        proc.wait(timeout=wait_s)
    except subprocess.TimeoutExpired:
        proc.terminate()
        time.sleep(3)
    with sync_playwright() as pw:
        ctx = open_context(pw, cfg, platform, headless=True)
        try:
            ok = session_cookie(ctx, platform) is not None
        finally:
            ctx.close()
    print(f"{platform}: " + ("logged in; session saved" if ok else "not logged in (no session cookie)"))
    return 0 if ok else 1


def login(cfg, platform, wait_s=900, manual=False):
    if platform not in SITES:
        raise SystemExit(f"login is only used for: {', '.join(SITES)}")
    if manual:
        return manual_login(cfg, platform, wait_s)
    user, pwd = credentials(cfg, platform)
    if not (user and pwd):
        raise SystemExit(f"no [{platform}] username/password in state/credentials.toml")
    with sync_playwright() as pw:
        ctx = open_context(pw, cfg, platform, headless=False)
        try:
            if session_cookie(ctx, platform):
                print(f"{platform}: already logged in")
                return 0
            print(f"{platform}: logging in as {user} ...", flush=True)
            res = auto_login(ctx, platform, user, pwd, wait_s, interactive=True)
            print(f"{platform}: " + {
                "ok": "logged in; session saved in the browser profile",
                "wrong_password": "the site says the password is wrong; fix state/credentials.toml",
                "limited": "the site has temporarily limited logins for this account; try again in some hours",
                "challenge": "verification was not completed in time; run the command again",
                "timeout": f"no session after {wait_s}s (last page {ctx.pages[0].url[:100] if ctx.pages else '?'})",
            }[res])
            return 0 if res == "ok" else 1
        finally:
            ctx.close()


# Cookie domains belonging to each platform. Only these are ever imported from a file.
COOKIE_DOMAINS = {"instagram": ("instagram.com",), "facebook": ("facebook.com",), "x": ("x.com", "twitter.com")}


def read_netscape_cookies(path, platform):
    """Cookies of one platform from a Netscape cookies.txt; every other site's cookie is ignored."""
    doms = COOKIE_DOMAINS[platform]
    out = {}
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        http_only = line.startswith("#HttpOnly_")
        if http_only:
            line = line[len("#HttpOnly_"):]
        if not line.strip() or line.startswith("#"):
            continue
        p = line.split("\t")
        if len(p) < 7:
            continue
        domain, _, path_, secure, expires, name, value = p[:7]
        bare = domain.lstrip(".")
        if not any(bare == d or bare.endswith("." + d) for d in doms):
            continue
        c = {"name": name, "value": value, "domain": domain, "path": path_ or "/",
             "secure": secure.upper() == "TRUE", "httpOnly": http_only, "sameSite": "Lax"}
        if expires not in ("", "0"):
            c["expires"] = float(expires)
        out[(domain, path_, name)] = c        # exports often list each cookie twice
    return list(out.values())


def import_cookies(cfg, platform, path):
    """Put the account owner's own session cookies for one platform into the collector's profile."""
    if platform not in SITES:
        raise SystemExit(f"cookie import is only used for: {', '.join(SITES)}")
    cookies = read_netscape_cookies(path, platform)
    if not cookies:
        print(f"{platform}: no {platform} cookies in {path}")
        return 1
    with sync_playwright() as pw:
        ctx = open_context(pw, cfg, platform, headless=True)
        try:
            ctx.add_cookies(cookies)
            ok = session_cookie(ctx, platform) is not None
        finally:
            ctx.close()
    print(f"{platform}: imported {len(cookies)} cookies; session cookie "
          f"({SITES[platform]['cookie']}) {'present' if ok else 'MISSING: the file has no login for this site'}")
    return 0 if ok else 1

