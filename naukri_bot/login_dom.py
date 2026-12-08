"""Inspect the ordinary Naukri login form without logging page content or credentials."""
import re
import time
from urllib.parse import urlparse
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from naukri_bot import web_progress

USER_SELECTORS = (
    "#usernameField", "#username", "input[autocomplete='username']",
    "input[type='email']", "input[name='email' i]", "input[name='username' i]",
    "input[type='text'][name*='user' i]", "input[placeholder*='email' i]",
    "input[placeholder*='username' i]", "input[aria-label*='email' i]",
)
PASSWORD_SELECTORS = ("#passwordField", "input[autocomplete='current-password']", "input[type='password']")

def allowed_login_origin(url):
    try:
        p = urlparse(url)
        return p.scheme == "https" and p.hostname in ("www.naukri.com", "naukri.com") and p.port in (None, 443)
    except ValueError:
        return False

def classify_page(title, text):
    sample = (title + "\n" + text[:2500]).lower()
    if re.search(r"access denied|request blocked|403 forbidden|you (?:don't|do not) have permission to access|your request has been blocked", sample):
        return "access_denied"
    if re.search(r"verify (?:that )?you are human|checking your browser|just a moment|complete the security check|unusual traffic|prove you are not a robot", sample):
        return "challenge"
    if re.search(r"this site can.t be reached|err_connection_|err_name_not_resolved|webpage not available", sample):
        return "browser_error"
    return "normal"

def _visible(driver, selectors):
    for selector in selectors:
        try:
            for element in driver.find_elements(By.CSS_SELECTOR, selector):
                if element.is_displayed() and element.is_enabled():
                    return element
        except WebDriverException:
            continue
    return None

def wait_for_form(driver, timeout=45):
    """Only use visible, enabled fields on the first-party HTTPS page."""
    deadline = time.monotonic() + timeout
    last = "missing_both"
    while True:
        try:
            url = driver.current_url
            if not allowed_login_origin(url):
                if url not in ("about:blank", ""):
                    return None, None, "unexpected_origin"
            else:
                body = driver.execute_script("return document.body ? document.body.innerText.slice(0,2500) : ''") or ""
                state = classify_page(driver.title or "", body)
                if state != "normal":
                    return None, None, state
                u = _visible(driver, USER_SELECTORS)
                p = _visible(driver, PASSWORD_SELECTORS)
                if u is not None and p is not None:
                    return u, p, "ready"
                last = "missing_password" if u is not None else ("missing_username" if p is not None else "missing_both")
        except WebDriverException:
            last = "browser_error"
        if time.monotonic() >= deadline:
            return None, None, last
        time.sleep(0.75)
