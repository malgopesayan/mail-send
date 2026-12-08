"""Finish an "enter the code we e-mailed you" / "confirm your e-mail" step using the mailbox.

Used by the Naukri login and by the company-site applier. Deterministic (no AI): it finds the code box(es) on the
page, waits for the mail, types the number, presses the verify button. Mail text never reaches an AI model."""
import re
import time

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from naukri_bot.browser import human_click, human_type, page_text
from naukri_bot.util import logger

VERIFY_TEXT_RE = re.compile(
    r"\botp\b|one[- ]time (password|code|pin)|verification code|verify your (e-?mail|account|identity|mobile|number)|"
    r"enter (the |your )?\d[- ]digit|enter (the )?code|security code|confirmation code|we('ve| have)? sent (you )?(a |an |the )?"
    r"(code|otp|e-?mail|link|verification)|check your (e-?mail|inbox)|confirm your e-?mail", re.I)
LINK_TEXT_RE = re.compile(r"(check your (e-?mail|inbox)|click (on )?the (link|button) (in|we)|confirm your e-?mail|verification (link|e-?mail)|"
                          r"we('ve| have)? sent (you )?(a |an )?(e-?mail|link))", re.I)

# Visible text-ish inputs that are probably a code box: single-digit boxes are grouped.
CODE_INPUTS_JS = r"""
document.querySelectorAll('[data-nbv]').forEach(e => e.removeAttribute('data-nbv'));
const vis = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden' && getComputedStyle(e).display !== 'none';
const words = /otp|code|verif|pin|passcode|token/i, deny = /zip|postal|promo|coupon|search|captcha|phone|mobile|email|e-mail|username|password/i;
const out = []; let n = 0;
for (const e of document.querySelectorAll('input')) {
  const t = (e.getAttribute('type') || 'text').toLowerCase();
  if (!['text', 'tel', 'number', 'password', ''].includes(t) || !vis(e) || e.disabled || e.readOnly) continue;
  const meta = [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), e.getAttribute('autocomplete'), e.className,
                (e.labels && e.labels[0] ? e.labels[0].innerText : '')].join(' ');
  const one = e.maxLength === 1;
  const ok = (words.test(meta) && !deny.test(meta.replace(/one-time-code/i, 'otp'))) || (one && !deny.test(meta)) ||
             /one-time-code/i.test(meta);
  if (!ok) continue;
  e.setAttribute('data-nbv', String(++n));
  out.push({n: n, one: one});
}
return out;
"""
BUTTON_JS = r"""
const vis = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden' && getComputedStyle(e).display !== 'none';
const good = /^(verify|submit|confirm|continue|next|login|log in|sign in|proceed|validate|done)\b/i;
const bad = /resend|cancel|back|change|google|linkedin|facebook|apple|use password|edit/i;
for (const b of document.querySelectorAll('button, input[type=submit], [role=button]')) {
  const t = (b.innerText || b.value || b.getAttribute('aria-label') || '').trim();
  if (!t || !vis(b) || b.disabled || bad.test(t) || !good.test(t)) continue;
  b.setAttribute('data-nbv-btn', '1'); return t;
}
return '';
"""


def wants_verification(driver) -> bool:
    return bool(VERIFY_TEXT_RE.search(page_text(driver)[:3000]))


def code_inputs(driver) -> list:
    try:
        info = driver.execute_script(CODE_INPUTS_JS) or []
    except WebDriverException:
        return []
    els = []
    for it in info:
        try:
            els.extend(driver.find_elements(By.CSS_SELECTOR, f"[data-nbv='{it['n']}']"))
        except WebDriverException:
            pass
    return els


def enter_code(driver, cfg: dict, code: str) -> bool:
    boxes = code_inputs(driver)
    if not boxes:
        return False
    try:
        singles = [b for b in boxes if b.get_attribute("maxlength") == "1"]
        if len(singles) >= 4 and len(singles) >= len(code) - 1:
            for b, ch in zip(singles, code):
                human_click(driver, b)
                b.send_keys(ch)
                time.sleep(0.15)
        else:
            human_click(driver, boxes[0])
            human_type(boxes[0], code)
    except WebDriverException as exc:
        logger.info("  could not type the code: %s", str(exc)[:100])
        return False
    time.sleep(0.8)
    try:
        label = driver.execute_script(BUTTON_JS)
        if label:
            btn = driver.find_elements(By.CSS_SELECTOR, "[data-nbv-btn='1']")
            if btn:
                human_click(driver, btn[0])
                logger.info("  pressed '%s'", label[:30])
        else:
            boxes[-1].send_keys(Keys.ENTER)          # many forms submit on their own or on Enter
    except WebDriverException:
        pass
    time.sleep(3)
    return True


def try_verify(driver, cfg: dict, mailbox, since: float, senders=None, host_hint: str = "") -> str:
    """Complete a verification step on the current page. Returns "code", "link" or "" (nothing was done).
    `since` = unix time when the mail was triggered (a little earlier is fine)."""
    if mailbox is None or not mailbox.enabled:
        return ""
    if code_inputs(driver):
        code = mailbox.wait_for_code(since, senders)
        if code and enter_code(driver, cfg, code):
            return "code"
        return ""
    if LINK_TEXT_RE.search(page_text(driver)[:3000]):
        link = mailbox.wait_for_link(since, host_hint, senders)
        if link:
            driver.get(link)
            time.sleep(3)
            return "link"
    return ""
