"""Self-healing selector layer.

Flow when something can't be found / the application doesn't continue:
  1. the full page is saved to healing/html/<time>_<name>.html (+ a .png screenshot),
  2. a cleaned, size-capped copy of that HTML goes to the NVIDIA model,
  3. the model proposes CSS selectors (or, for a stuck application, the next safe actions),
  4. every proposal is VERIFIED against the live page before use,
  5. a verified selector is cached in healing/learned_selectors.json and tried first from then on.
So a Naukri redesign (hashed class names, renamed ids) fixes itself after one failed lookup.
"""
import json
import os
import re
import time
from datetime import datetime

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By

from naukri_bot.ai import AIError, NvidiaClient
from naukri_bot.browser import human_click, human_type, page_text
from naukri_bot.util import logger

KEEP_ATTRS = {"id", "class", "name", "type", "role", "aria-label", "placeholder", "href", "data-testid",
              "data-test", "data-id", "value", "contenteditable", "for", "title", "disabled", "checked", "tabindex"}
DROP_TAGS = ["script", "style", "svg", "noscript", "link", "meta", "iframe", "picture", "video", "canvas", "path", "head"]
BANNED_ACTION_WORDS = re.compile(
    r"log\s?out|sign\s?out|delete|remove|deactivate|close account|payment|pay now|upgrade|premium|subscribe|"
    r"buy|purchase|unsubscribe|checkout|download", re.I)


def trim_html(html: str, max_chars: int = 45000) -> str:
    """Strip an HTML page down to the structure an LLM needs to write selectors."""
    from bs4 import BeautifulSoup
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")
    for t in soup(DROP_TAGS):
        t.decompose()
    from bs4 import Comment
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for tag in soup.find_all(True):
        attrs = {}
        for k, v in list(tag.attrs.items()):
            if k in KEEP_ATTRS or k.startswith("data-"):
                if isinstance(v, list):
                    v = " ".join(v)
                v = str(v)
                attrs[k] = v[:90]
        tag.attrs = attrs
    for s in soup.find_all(string=True):
        txt = " ".join(str(s).split())
        if len(txt) > 70:
            txt = txt[:70] + "…"
        s.replace_with(txt)
    body = soup.body or soup
    out = re.sub(r">\s+<", "><", str(body))
    out = re.sub(r"\s{2,}", " ", out)
    if len(out) > max_chars:
        out = out[:max_chars] + "<!-- truncated -->"
    return out


class Healer:
    def __init__(self, driver, cfg: dict, ai: NvidiaClient, registry: dict, profile_brief: str = ""):
        self.driver = driver
        self.cfg = cfg
        self.hc = cfg["healing"]
        self.ai = ai
        self.registry = registry
        self.profile_brief = profile_brief
        self.dir = os.path.join(cfg["root"], self.hc.get("dir", "healing"))
        self.html_dir = os.path.join(self.dir, "html")
        os.makedirs(self.html_dir, exist_ok=True)
        self.learned_path = os.path.join(self.dir, "learned_selectors.json")
        self.learned: dict[str, list[str]] = self._load()
        self.heals_this_run = 0
        self.attempts: dict[str, int] = {}
        self.healed_names: list[str] = []

    # ------------------------------------------------------------------ persistence
    def _load(self) -> dict:
        try:
            with open(self.learned_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save(self) -> None:
        with open(self.learned_path, "w", encoding="utf-8") as f:
            json.dump(self.learned, f, indent=2)

    # ------------------------------------------------------------------ lookup
    def candidates(self, name: str) -> list[str]:
        base = self.registry.get(name, {}).get("selectors", [])
        out = []
        for s in self.learned.get(name, []) + base:
            if s not in out:
                out.append(s)
        return out

    @staticmethod
    def _query(root, sel: str):
        if sel.startswith("xpath:"):
            return root.find_elements(By.XPATH, sel[6:])
        return root.find_elements(By.CSS_SELECTOR, sel)

    @staticmethod
    def _shown(els):
        out = []
        for e in els:
            try:
                if e.is_displayed():
                    out.append(e)
            except WebDriverException:
                continue
        return out

    def _try(self, name: str, root, visible: bool, selectors: list[str] | None = None):
        for sel in (selectors or self.candidates(name)):
            try:
                els = self._query(root, sel)
            except WebDriverException:
                continue
            if visible:
                els = self._shown(els)
            if els:
                return els, sel
        return [], None

    def find_all(self, name: str, root=None, timeout: float = 5.0, heal: bool | None = None, visible: bool = True):
        root = root or self.driver
        if heal is None:
            heal = not self.registry.get(name, {}).get("optional", False)
        end = time.time() + timeout
        while True:
            els, sel = self._try(name, root, visible)
            if els:
                return els
            if time.time() >= end:
                break
            time.sleep(0.4)
        if heal and self.hc.get("enabled") and self.ai.enabled:
            new = self.heal(name, root)
            if new:
                els, _ = self._try(name, root, visible, new)
                return els
        return []

    def find(self, name: str, root=None, timeout: float = 5.0, heal: bool | None = None, visible: bool = True):
        els = self.find_all(name, root, timeout, heal, visible)
        return els[0] if els else None

    # ------------------------------------------------------------------ evidence
    def snapshot(self, tag: str) -> str:
        """Save the current page as .html (+ .png). Returns the html path."""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", tag)[:60]
        base = os.path.join(self.html_dir, f"{stamp}_{safe}")
        try:
            with open(base + ".html", "w", encoding="utf-8") as f:
                f.write(f"<!-- url: {self.driver.current_url} -->\n" + self.driver.page_source)
        except Exception as e:
            logger.info("could not save page html: %s", e)
        try:
            self.driver.save_screenshot(base + ".png")
        except Exception:
            pass
        logger.info("Saved page for healing: %s.html", base)
        return base + ".html"

    # ------------------------------------------------------------------ selector healing
    def heal(self, name: str, root=None) -> list[str] | None:
        info = self.registry.get(name, {})
        key = f"{name}@{self._url_key()}"
        if self.heals_this_run >= self.hc.get("max_heals_per_run", 20):
            return None
        if self.attempts.get(key, 0) >= self.hc.get("max_attempts_per_element", 2):
            return None
        self.attempts[key] = self.attempts.get(key, 0) + 1
        self.heals_this_run += 1
        path = self.snapshot(f"missing_{name}")
        try:
            html = self.driver.page_source
        except WebDriverException:
            return None
        proposals = self.propose_selectors(name, info.get("desc", name), self.candidates(name), self.driver.current_url, html)
        good = []
        for sel in proposals:
            if self._verify(sel, root, info.get("min_count", 1)):
                good.append(sel)
        if not good:
            logger.info("Healing '%s': model proposed %s but none matched the live page", name, proposals)
            return None
        self.learned[name] = good + [s for s in self.learned.get(name, []) if s not in good]
        self._save()
        self.healed_names.append(name)
        logger.info("Healed '%s' -> %s (cached)", name, good[0])
        return good

    def propose_selectors(self, name: str, desc: str, failed: list[str], url: str, html: str) -> list[str]:
        trimmed = trim_html(html, self.hc.get("max_html_chars", 45000))
        system = ("You repair broken CSS selectors for a browser-automation script on the Naukri.com job site. "
                  "You are given the current page HTML (cleaned). Prefer stable hooks: id, name, data-*, aria-label, "
                  "role, or class-name PREFIXES via [class*='...'] — class names ending in random hashes change often. "
                  "Never use :contains(). Selectors must be valid for document.querySelectorAll.")
        user = (f"Element needed: {name}\nWhat it is: {desc}\nPage URL: {url}\n"
                f"Selectors that no longer match: {json.dumps(failed)}\n\n"
                f"PAGE HTML:\n{trimmed}\n\n"
                'Return JSON: {"selectors": ["<best css>", "<alternative css>", "<alternative css>"], "reason": "<short>"}. '
                "Give 1-3 selectors, best first. If the element is truly not on the page return {\"selectors\": []}.")
        try:
            data = self.ai.ask_json(user, system=system)
        except AIError as e:
            logger.info("Healing AI call failed: %s", e)
            return []
        sels = data.get("selectors", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        return [s.strip() for s in sels if isinstance(s, str) and 0 < len(s.strip()) < 250 and "javascript:" not in s]

    def _verify(self, sel: str, root, min_count: int = 1) -> bool:
        try:
            els = self._shown(self._query(root or self.driver, sel))
        except WebDriverException:
            return False
        return len(els) >= min_count

    def _url_key(self) -> str:
        try:
            u = self.driver.current_url.split("?")[0]
            return re.sub(r"\d{5,}", "N", u)[:80]
        except WebDriverException:
            return "?"

    # ------------------------------------------------------------------ "application doesn't continue"
    def unstick(self, goal: str, extra: str = "") -> str:
        """The flow is stuck (unknown dialog, new step, validation error...). Save the page, let the model read it
        and propose the next safe actions, run them, and report 'applied' | 'progress' | 'blocked' | 'none'."""
        if not (self.hc.get("enabled") and self.ai.enabled):
            return "none"
        if self.heals_this_run >= self.hc.get("max_heals_per_run", 20) + 10:
            return "none"
        self.heals_this_run += 1
        self.snapshot("stuck_flow")
        try:
            html = self.driver.page_source
        except WebDriverException:
            return "none"
        trimmed = trim_html(html, self.hc.get("max_html_chars", 45000))
        system = ("You operate a browser for a job seeker on Naukri.com. The automation got stuck while applying to a job. "
                  "Read the page HTML and decide the next step. Only propose actions that continue THE APPLICATION "
                  "(answer a question, pick an option, press Save/Submit/Next/Apply/Continue/Skip, dismiss a harmless popup). "
                  "Never log out, delete, pay, upgrade, subscribe or download anything. Answer questions truthfully from the profile; "
                  "if the profile does not contain the answer, choose the most conservative honest option.")
        user = (f"GOAL: {goal}\n{extra}\nCANDIDATE PROFILE:\n{self.profile_brief}\n\nPAGE URL: {self.driver.current_url}\n"
                f"VISIBLE TEXT (truncated):\n{page_text(self.driver)[:1500]}\n\nPAGE HTML:\n{trimmed}\n\n"
                'Return JSON: {"state": "applied" | "blocked" | "need_action", "actions": '
                '[{"do": "click" | "type", "selector": "<css selector>", "text": "<text to type, for type only>", "why": "<short>"}]}. '
                "Max 3 actions. state=applied only if the page clearly confirms the application was submitted. "
                "state=blocked if the job cannot be applied to (expired, login required, limit reached).")
        try:
            data = self.ai.ask_json(user, system=system)
        except AIError as e:
            logger.info("unstick AI call failed: %s", e)
            return "none"
        if not isinstance(data, dict):
            return "none"
        state = str(data.get("state", "")).lower()
        if state in ("applied", "blocked"):
            return state
        done = 0
        for act in (data.get("actions") or [])[: self.hc.get("max_unstick_steps", 6)]:
            if self._run_action(act):
                done += 1
        return "progress" if done else "none"

    def _run_action(self, act: dict) -> bool:
        if not isinstance(act, dict):
            return False
        sel = str(act.get("selector", "")).strip()
        kind = str(act.get("do", "")).lower()
        if not sel or kind not in ("click", "type"):
            return False
        try:
            els = self._shown(self._query(self.driver, sel))
        except WebDriverException:
            return False
        if not els:
            logger.info("unstick: selector %r matches nothing visible, skipped", sel)
            return False
        el = els[0]
        try:
            label = " ".join(filter(None, [el.text, el.get_attribute("aria-label"), el.get_attribute("id"), el.get_attribute("href")]))
        except WebDriverException:
            label = ""
        if BANNED_ACTION_WORDS.search(label) or BANNED_ACTION_WORDS.search(sel):
            logger.info("unstick: refusing risky action on %r (%s)", sel, label[:60])
            return False
        logger.info("unstick: %s %s (%s)", kind, sel, str(act.get("why", ""))[:80])
        if kind == "click":
            return human_click(self.driver, el)
        text = str(act.get("text", ""))
        if not text or BANNED_ACTION_WORDS.search(text):
            return False
        human_click(self.driver, el)
        human_type(el, text)
        time.sleep(0.4)
        return True


def offline_heal(ai: NvidiaClient, cfg: dict, registry: dict, name: str, html_file: str) -> list[str]:
    """Use a saved healing/html/*.html page (no browser) to get replacement selectors. Verified with CSS parsing."""
    from bs4 import BeautifulSoup
    with open(html_file, encoding="utf-8", errors="replace") as f:
        html = f.read()
    h = Healer.__new__(Healer)
    h.hc, h.ai = cfg["healing"], ai
    info = registry.get(name, {})
    sels = Healer.propose_selectors(h, name, info.get("desc", name), info.get("selectors", []), "(saved file)", html)
    soup = BeautifulSoup(html, "lxml")
    good = []
    for s in sels:
        try:
            if soup.select(s):
                good.append(s)
        except Exception:
            pass
    return good
