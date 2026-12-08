"""Remember the Naukri login so the person logs in ONCE.

Two layers keep the login:
  1. the persistent Chrome profile (<data dir>/chrome-profile). Chrome keeps cookies that have an expiry date,
     but DROPS session cookies when it closes - and some login cookies are session cookies;
  2. <data dir>/session.json (owner-only): after every successful login the naukri.com cookies are written here and
     put back into a fresh browser if Chrome lost them. This also lets a headless run use a login that was done
     in a visible window, even on another profile directory.

The file holds login cookies = the same power as your password for that site. It never leaves this machine
(it is not uploaded to Firestore) and `python -m naukri_bot.run --logout` deletes it.
"""
import json
import os
import time

from selenium.common.exceptions import WebDriverException

from naukri_bot.util import logger

SESSION_FILE = "session.json"
DOMAIN_KEY = "naukri.com"
AUTH_COOKIE = "nauk_at"


def session_path(cfg: dict) -> str:
    return os.path.join(cfg["root"], SESSION_FILE)


def profile_dir(cfg: dict) -> str:
    return os.path.expanduser(cfg["run"].get("profile_dir") or os.path.join(cfg["root"], "chrome-profile"))


def has_saved_session(cfg: dict) -> bool:
    return _load(cfg) is not None


def _load(cfg: dict) -> dict | None:
    try:
        with open(session_path(cfg), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("cookies"):
        return None
    age_days = (time.time() - float(data.get("saved_at", 0))) / 86400
    if age_days > float(cfg["account"].get("session_max_age_days", 30)):
        return None
    return data


def save_session(driver, cfg: dict) -> bool:
    """Write the naukri.com cookies of the current browser. Returns True when a login cookie was present."""
    if not cfg["account"].get("remember_session", True):
        return False
    try:
        cookies = [c for c in driver.get_cookies() if DOMAIN_KEY in (c.get("domain") or "")]
    except WebDriverException:
        return False
    if not any(c.get("name") == AUTH_COOKIE for c in cookies):
        return False
    os.makedirs(cfg["root"], exist_ok=True)
    path = session_path(cfg)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"saved_at": time.time(), "cookies": cookies}, f)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return True


def restore_session(driver, cfg: dict) -> int:
    """Put the saved cookies back. The browser must already be on a naukri.com page. Returns how many were set."""
    data = _load(cfg)
    if not data:
        return 0
    n = 0
    now = time.time()
    for c in data["cookies"]:
        ck = {k: c[k] for k in ("name", "value", "path", "domain", "secure", "httpOnly") if k in c}
        if "sameSite" in c and c["sameSite"] in ("Strict", "Lax", "None"):
            ck["sameSite"] = c["sameSite"]
        # a session cookie (no expiry) would vanish again when this browser closes: give it a week
        ck["expiry"] = int(c["expiry"]) if c.get("expiry") else int(now + 7 * 86400)
        if ck["expiry"] < now:
            continue
        try:
            driver.add_cookie(ck)
            n += 1
        except WebDriverException:
            continue
    logger.info("Restored %d saved Naukri cookies.", n)
    return n


def clear_session(cfg: dict, wipe_profile: bool = False) -> None:
    try:
        os.remove(session_path(cfg))
    except OSError:
        pass
    if wipe_profile:
        import shutil
        shutil.rmtree(profile_dir(cfg), ignore_errors=True)
