"""Chrome session + human-like interaction helpers.

What "not detected" means here (honest version): the bot looks and behaves like a person using their
own browser. It cannot be guaranteed invisible, so it also keeps volumes low.
  * a real, headed Chrome with a persistent profile (cookies/history/localStorage survive between runs,
    so you log in once and Naukri sees the same "device" every day)
  * undetected-chromedriver (removes the automation markers Selenium normally leaves)
  * human pacing: random delays, occasional long breaks, per-run and per-day caps
  * mouse moves onto elements before clicking, key-by-key typing, gradual scrolling
"""
import os
import pathlib
import random
import re
import sys
import time

from selenium.common.exceptions import (ElementClickInterceptedException, JavascriptException,
                                        StaleElementReferenceException, TimeoutException, WebDriverException)
from selenium.webdriver import ActionChains
from selenium.webdriver.common.keys import Keys

from naukri_bot.util import human_sleep, logger


def default_profile_dir() -> str:
    return str(pathlib.Path.home() / ".naukri-bot-profile")


def headless_user_agent(driver_or_ua: str) -> str:
    """Headless Chrome announces itself as "HeadlessChrome" in the user agent. Use the normal Chrome string instead."""
    return re.sub(r"Headless", "", driver_or_ua or "").strip()


def clear_profile_locks(profile: str) -> None:
    """A Chrome that was killed leaves Singleton* files behind and the next start then refuses the profile."""
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            os.remove(os.path.join(profile, name))
        except OSError:
            pass


def chrome_major() -> int | None:
    import subprocess
    cmds = []
    if sys.platform.startswith("win"):
        try:
            import winreg
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, r"Software\Google\Chrome\BLBeacon") as k:
                        return int(winreg.QueryValueEx(k, "version")[0].split(".")[0])
                except OSError:
                    continue
        except Exception:
            pass
        return None
    if sys.platform == "darwin":
        cmds = [["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--version"]]
    else:
        cmds = [["google-chrome", "--version"], ["chromium", "--version"], ["chromium-browser", "--version"]]
    for c in cmds:
        try:
            out = subprocess.run(c, capture_output=True, text=True, timeout=10).stdout
            return int(out.strip().split()[-1].split(".")[0])
        except Exception:
            continue
    return None


def create_driver(cfg: dict, plain: bool = False):
    """Returns a ready WebDriver. `plain=True` forces vanilla Selenium (used by tests)."""
    run = cfg["run"]
    profile = os.path.expanduser(run.get("profile_dir") or os.path.join(cfg["root"], "chrome-profile"))
    os.makedirs(profile, exist_ok=True)
    clear_profile_locks(profile)
    use_uc = run.get("use_undetected_chromedriver", True) and not plain
    if use_uc:
        import undetected_chromedriver as uc
        opts = uc.ChromeOptions()
    else:
        from selenium import webdriver
        opts = webdriver.ChromeOptions()
    if run.get("standard_browser"):
        # Return when the document is interactive; do not wait for every third-party asset.
        opts.page_load_strategy = "eager"
        # Small servers (e.g. Render free: 512 MB, shared CPU) cannot render Naukri's heavy pages quickly.
        for flag in ("--disable-extensions", "--disable-background-networking", "--disable-sync",
                     "--disable-default-apps", "--disable-component-update", "--metrics-recording-only",
                     "--mute-audio", "--blink-settings=imagesEnabled=false", "--renderer-process-limit=1",
                     "--disable-features=Translate,MediaRouter,OptimizationHints",
                     "--js-flags=--max-old-space-size=256"):
            opts.add_argument(flag)
    opts.add_argument(f"--user-data-dir={profile}")
    opts.add_argument("--lang=en-IN")
    opts.add_argument("--no-first-run")
    opts.add_argument("--no-default-browser-check")
    opts.add_argument("--disable-notifications")
    opts.add_argument("--password-store=basic")
    headless = bool(run.get("headless"))
    if headless:
        # "new" headless = the real Chrome engine without a window (not the old stripped-down one)
        opts.add_argument("--headless=new")
        opts.add_argument("--window-size=1366,850")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--hide-scrollbars")
        if not run.get("standard_browser"):
            opts.add_argument("--disable-blink-features=AutomationControlled")
    if plain or headless or run.get("no_sandbox"):
        # servers / containers usually run as root, where Chrome's sandbox cannot start
        if plain or run.get("no_sandbox") or (hasattr(os, "geteuid") and os.geteuid() == 0):
            opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
    if use_uc:
        major = run.get("chrome_version_main") or chrome_major()
        logger.info("Starting Chrome (undetected driver, chrome major=%s). First start downloads the driver...", major)
        driver = uc.Chrome(options=opts, version_main=major) if major else uc.Chrome(options=opts)
    else:
        from selenium import webdriver
        logger.info("Starting Chrome (plain selenium - NO stealth patches)")
        if os.environ.get("CHROME_BIN"):
            opts.binary_location = os.environ["CHROME_BIN"]
        drv = os.environ.get("CHROMEDRIVER_PATH")
        if drv:
            from selenium.webdriver.chrome.service import Service
            if run.get("standard_browser"):
                # Capture only startup diagnostics temporarily and classify them locally.
                import tempfile
                from naukri_bot import web_progress
                with tempfile.TemporaryDirectory() as tmp:
                    log_path = os.path.join(tmp, "chromedriver.log")
                    service = Service(drv, log_output=log_path)
                    try:
                        driver = webdriver.Chrome(options=opts, service=service)
                    except Exception as exc:
                        try:
                            with open(log_path, "rb") as log:
                                details = log.read(65536).decode("utf-8", errors="replace")
                        except OSError:
                            details = ""
                        web_progress.emit("Error", error=web_progress.classify(exc, details))
                        raise
            else:
                driver = webdriver.Chrome(options=opts, service=Service(drv))
        else:
            driver = webdriver.Chrome(options=opts)
    if headless:
        if not run.get("standard_browser"):
            _mask_headless(driver)
    else:
        try:
            driver.maximize_window()
        except WebDriverException:
            pass
    if run.get("standard_browser"):
        _block_heavy_assets(driver)
    driver.set_page_load_timeout(75 if run.get("standard_browser") else 60)
    return driver


def _block_heavy_assets(driver) -> None:
    """Skip images, fonts and media: forms, buttons and text still render, but pages load far lighter."""
    try:
        driver.execute_cdp_cmd("Network.enable", {})
        driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": [
            "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.svg", "*.ico",
            "*.mp4", "*.webm", "*.woff", "*.woff2", "*.ttf"]})
    except Exception as exc:  # noqa: BLE001  (not every driver build supports CDP)
        logger.info("asset blocking skipped: %s", str(exc)[:80])


def _mask_headless(driver) -> None:
    """Make headless look like the normal browser: real user agent (no "HeadlessChrome"), a plausible language list."""
    try:
        ua = headless_user_agent(driver.execute_script("return navigator.userAgent"))
        driver.execute_cdp_cmd("Network.setUserAgentOverride", {"userAgent": ua, "acceptLanguage": "en-IN,en;q=0.9"})
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source":
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            "Object.defineProperty(navigator,'languages',{get:()=>['en-IN','en']});"})
    except Exception as exc:  # noqa: BLE001  (not every driver build supports CDP)
        logger.info("headless masking skipped: %s", str(exc)[:80])


def close_driver(driver) -> None:
    if driver is None:
        return
    try:
        q = driver.quit
        driver.quit = lambda: None      # uc calls quit() again from __del__
        q()
    except Exception:
        pass


# ----------------------------------------------------------------- human-like actions
def human_scroll(driver, steps: int | None = None) -> None:
    """Scroll down in a few uneven steps, sometimes back up a little."""
    steps = steps or random.randint(2, 4)
    for _ in range(steps):
        try:
            driver.execute_script("window.scrollBy({top: arguments[0], behavior: 'smooth'});", random.randint(220, 520))
        except WebDriverException:
            return
        time.sleep(random.uniform(0.35, 0.9))
    if random.random() < 0.3:
        try:
            driver.execute_script("window.scrollBy({top: arguments[0], behavior: 'smooth'});", -random.randint(80, 200))
        except WebDriverException:
            pass
        time.sleep(random.uniform(0.2, 0.5))


def scroll_into_view(driver, el) -> None:
    try:
        driver.execute_script("arguments[0].scrollIntoView({block:'center', inline:'nearest'});", el)
    except (WebDriverException, StaleElementReferenceException):
        pass
    time.sleep(random.uniform(0.25, 0.6))


def human_click(driver, el, cfg: dict | None = None) -> bool:
    """Scroll to the element, glide the mouse onto it (with a small random offset) and click.
    Falls back to a JS click if the real click is intercepted. Returns True if a click was sent."""
    scroll_into_view(driver, el)
    try:
        size = el.size
        dx = int(random.uniform(-0.25, 0.25) * max(size.get("width", 0), 4))
        dy = int(random.uniform(-0.25, 0.25) * max(size.get("height", 0), 4))
        ActionChains(driver).move_to_element_with_offset(el, dx, dy).pause(random.uniform(0.08, 0.3)).click().perform()
        return True
    except (ElementClickInterceptedException, WebDriverException, StaleElementReferenceException) as e:
        logger.info("real click failed (%s), using JS click", type(e).__name__)
        try:
            driver.execute_script("arguments[0].click();", el)
            return True
        except (WebDriverException, JavascriptException):
            return False


def human_type(el, text: str, clear: bool = True) -> None:
    """Type key by key with uneven gaps; roughly 1 in 35 keys gets a thinking pause."""
    if clear:
        try:
            el.clear()
        except WebDriverException:
            pass
        try:   # contenteditable / stubborn inputs
            el.send_keys(Keys.CONTROL, "a")
            el.send_keys(Keys.BACKSPACE)
        except WebDriverException:
            pass
    for ch in str(text):
        el.send_keys(ch)
        time.sleep(random.uniform(0.04, 0.17))
        if random.randint(1, 35) == 1:
            time.sleep(random.uniform(0.3, 0.9))


def page_text(driver) -> str:
    try:
        return driver.execute_script("return document.body ? document.body.innerText : ''") or ""
    except WebDriverException:
        return ""


def go(driver, url: str, cfg: dict) -> None:
    """Navigate, then behave like someone who just landed on the page."""
    if not cfg["run"].get("standard_browser"):
        driver.get(url)
    else:
        from naukri_bot import web_progress
        try:
            driver.get(url)
        except TimeoutException:
            web_progress.emit("Step", step="navigation_retry")
            try:
                driver.execute_script("window.stop()")
            except WebDriverException:
                pass
            # One retry of ordinary page navigation only; never retry form submission.
            try:
                driver.get(url)
            except TimeoutException:
                web_progress.emit("Step", step="navigation_timeout")
                raise
    time.sleep(random.uniform(1.2, 2.4))
    human_sleep(cfg["run"]["delay_between_actions"])
