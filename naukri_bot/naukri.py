"""The Naukri.com flow: login -> search -> read cards -> open job -> Apply -> answer chatbot questions -> log."""
import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlparse

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from naukri_bot.answers import Answerer
from naukri_bot.browser import go, human_click, human_scroll, human_type, page_text
from naukri_bot.external import ExternalApplier
from naukri_bot.selfheal import Healer
from naukri_bot.session import clear_session, restore_session, save_session
from naukri_bot import verification, web_progress
from naukri_bot.util import (append_history, applied_today, human_sleep, job_id_from_url, logger, read_history,
                          slugify)

HOME = "https://www.naukri.com/"
WRONG_LOGIN_RE = re.compile(r"invalid (details|credentials|username|password)|incorrect (password|email|username)|wrong password|"
                            r"account (is )?(locked|blocked)|no account (found|exists)", re.I)
LOGIN_URL = "https://www.naukri.com/nlogin/login"

# Every element the bot needs. First selector that matches wins; learned (healed) selectors go first.
# optional=True -> absence is normal (e.g. no chatbot), so the AI is NOT asked to repair it.
ELEMENTS = {
    "login_username": {"desc": "email / username input on the Naukri login form",
                       "selectors": ["#usernameField", "input[placeholder*='Email' i]", "input[type='text'][name*='user' i]"]},
    "login_password": {"desc": "password input on the Naukri login form",
                       "selectors": ["#passwordField", "input[type='password']"]},
    "login_submit": {"desc": "Login submit button on the login form",
                     "selectors": ["button[type='submit']", "button.loginButton", "button[class*='login' i]"]},
    "logged_in_marker": {"desc": "something only shown when logged in (profile avatar / drawer)", "optional": True,
                         "selectors": ["div.nI-gNb-drawer__icon", "div.nI-gNb-drawer", "a[href*='/mnjuser/profile']",
                                       "img[alt*='profile' i]", "[class*='nI-gNb-drawer']"]},
    "login_button_header": {"desc": "Login button in the header (only when logged out)", "optional": True,
                            "selectors": ["#login_Layer", "a[title='Jobseeker Login']", "a[href*='nlogin/login']"]},
    "job_card": {"desc": "one job result card in the search results list",
                 "selectors": ["div.srp-jobtuple-wrapper", "div.cust-job-tuple", "article.jobTuple", "div[class*='jobTuple']"]},
    "card_title": {"desc": "job title link inside a job result card (href = job page)",
                   "selectors": ["a.title", "a[class*='title']", "a[href*='job-listings']"]},
    "card_company": {"desc": "company name inside a job result card", "optional": True,
                     "selectors": ["a.comp-name", "a[class*='comp-name']", "span[class*='comp-name']", "[class*='subTitle']"]},
    "card_exp": {"desc": "experience required (e.g. '1-3 Yrs') inside a job result card", "optional": True,
                 "selectors": ["span.expwdth", "span[class*='expwdth']", "span[class*='exp']"]},
    "card_loc": {"desc": "job location inside a job result card", "optional": True,
                 "selectors": ["span.locWdth", "span[class*='locWdth']", "span[class*='loc']"]},
    "job_title": {"desc": "job title heading on the job detail page",
                  "selectors": ["h1[class*='jd-header-title']", "h1.jd-header-title", "h1"]},
    "job_company": {"desc": "company name on the job detail page", "optional": True,
                    "selectors": ["div[class*='jd-header-comp-name'] a", "a[class*='comp-name']", "[class*='jd-header-comp-name']"]},
    "job_desc": {"desc": "job description text block on the job detail page", "optional": True,
                 "selectors": ["div[class*='JDC__dang-inner-html']", "section[class*='job-desc-container']",
                               "div.job-desc", "div[class*='dang-inner-html']", "section[class*='job-desc']"]},
    "apply_button": {"desc": "the main blue 'Apply' button on the job detail page (NOT 'Apply on company site')",
                     "selectors": ["button#apply-button", "button.apply-button", "button[class*='apply-button']", "button[id*='apply' i]"]},
    "external_button": {"desc": "'Apply on company site' button", "optional": True,
                        "selectors": ["#company-site-button", "button[class*='company-site']", "a[class*='company-site']"]},
    "already_applied": {"desc": "'Applied' marker shown when you already applied", "optional": True,
                        "selectors": ["#already-applied", "[class*='already-applied']"]},
    "chat_drawer": {"desc": "the application questionnaire chat drawer / dialog", "optional": True,
                    "selectors": ["div[class*='chatbot_DrawerContentWrapper']", "div[class*='chatbot_Drawer']", "div[class*='chatbot']"]},
    "chat_message": {"desc": "a message bubble from the recruiter bot inside the chat drawer", "optional": True,
                     "selectors": ["div.botMsg", "div[class*='botMsg']", "li.botItem", "div[class*='botItem']", "div[class*='botMessage']"]},
    "chat_option": {"desc": "a clickable answer option (radio / chip / checkbox label) in the chat drawer", "optional": True,
                    "selectors": ["div.ssrc__radio-btn-container label", "label[class*='ssrc__label']", "div[class*='chatbot_Chip']",
                                  "div.chipsContainer div.chip", "div[class*='chipItem']", "div.multiselect label", "label[for*='radio' i]"]},
    "chat_text_input": {"desc": "the free-text answer box in the chat drawer", "optional": True,
                        "selectors": ["div.textArea[contenteditable='true']", "div[contenteditable='true']", "div[class*='chatbot'] textarea",
                                      "div[class*='chatbot'] input[type='text']"]},
    "chat_send": {"desc": "the Send / Save button in the chat drawer", "optional": True,
                  "selectors": ["div.sendMsg", "div[class*='sendMsg']", "button[class*='sendMsg']", "div.send button", "div[class*='chatbot'] button[type='submit']"]},
}

SUCCESS_RE = re.compile(r"successfully applied|application (has been )?(sent|submitted)|you have applied|applied to .{0,80}successfully", re.I)
CLOSED_RE = re.compile(r"no longer (accepting|available)|job (has )?(been )?(expired|closed)|this job is closed|position has been filled", re.I)
LIMIT_RE = re.compile(r"(daily|day)\s+(apply\s+)?limit|reached (the |your )?(daily|maximum|max)|too many (applications|requests)", re.I)


class NeedLogin(Exception):
    pass


class DailyLimit(Exception):
    pass


@dataclass
class Job:
    id: str
    url: str
    title: str = ""
    company: str = ""
    experience: str = ""
    location: str = ""
    description: str = ""
    note: str = ""


def build_search_url(keyword: str, location: str, page: int, cfg: dict) -> str:
    s = cfg["search"]
    loc = (location or "").strip()
    remote = loc.lower() in ("remote", "work from home", "wfh")
    path = f"{slugify(keyword)}-jobs"
    if loc and not remote:
        path += f"-in-{slugify(loc)}"
    if page > 1:
        path += f"-{page}"
    q = [("k", keyword)]
    if loc and not remote:
        q.append(("l", loc))
    if s.get("experience") not in (None, ""):
        q.append(("experience", int(s["experience"])))
    if s.get("job_age_days"):
        q.append(("jobAge", int(s["job_age_days"])))
    modes = [m.lower() for m in s.get("work_mode", [])] + (["remote"] if remote else [])
    code = {"office": 0, "remote": 2, "hybrid": 3}
    for m in dict.fromkeys(modes):
        if m in code:
            q.append(("wfhType", code[m]))
    return f"{HOME}{path}?{urlencode(q)}"


def min_required_experience(text: str):
    m = re.search(r"(\d+)\s*(?:-|to)\s*\d+", text or "")
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\+?\s*(?:yrs?|years?)", text or "", re.I)
    return int(m.group(1)) if m else None


class NaukriBot:
    def __init__(self, driver, cfg: dict, ai, mailbox=None):
        self.d = driver
        self.mailbox = mailbox
        self.relogins = 0
        self.cfg = cfg
        self.run_cfg = cfg["run"]
        self.answerer = Answerer(cfg, ai)
        self.h = Healer(driver, cfg, ai, ELEMENTS, profile_brief=self.answerer.brief())
        self.ext = ExternalApplier(driver, cfg, ai, self.answerer)
        self.ext.mailbox = mailbox
        self.applied_csv = f"{cfg['root']}/all excels/applied.csv"
        self.failed_csv = f"{cfg['root']}/all excels/failed_or_skipped.csv"
        self.external_csv = f"{cfg['root']}/all excels/external_links.csv"
        self.seen = {r["job_id"] for p in (self.applied_csv, self.failed_csv, self.external_csv) for r in read_history(p)}
        self.stats = Counter()
        self.since_break = 0
        self.break_after = self._next_break()
        self.unanswered: list[str] = []

    # ================================================================== login
    def logged_in(self) -> bool:
        try:
            if any(c.get("name") == "nauk_at" for c in self.d.get_cookies()):
                return True
        except WebDriverException:
            pass
        if self.h.find("login_button_header", timeout=1, heal=False):
            return False
        return bool(self.h.find("logged_in_marker", timeout=2, heal=False))

    def _remember(self) -> None:
        """Save the login cookies so the next run (even headless) needs no login."""
        if save_session(self.d, self.cfg):
            web_progress.emit("Step", step="session_saved")
            logger.info("Login saved - you will not be asked again.")

    def ensure_login(self, force: bool = False) -> None:
        """Logged in already -> done. Else: saved session -> scripted login (+ OTP from your mailbox) -> manual login.
        In headless mode there is nobody to type, so the last step is replaced by a clear error.
        force=True: Naukri bounced us to the login page although a login cookie exists, so that cookie is dead -
        throw it (and the saved copy) away and log in again."""
        web_progress.emit("Step", step="home_open")
        go(self.d, HOME, self.cfg)
        web_progress.emit("Step", step="home_ready")
        if force:
            self.relogins += 1
            if self.relogins > 3:
                raise NeedLogin("Naukri keeps asking to log in again - stopping")
            try:
                self.d.delete_all_cookies()
            except WebDriverException:
                pass
            clear_session(self.cfg)
            logger.info("The Naukri session is no longer valid - logging in again.")
            go(self.d, HOME, self.cfg)
        web_progress.emit("Step", step="session_check")
        if self.logged_in():
            web_progress.emit("Step", step="login_success")
            logger.info("Logged in to Naukri.")
            self._remember()
            return
        web_progress.emit("Step", step="session_restore")
        if restore_session(self.d, self.cfg):
            web_progress.emit("Step", step="home_open")
            go(self.d, HOME, self.cfg)
            web_progress.emit("Step", step="home_ready")
            if self.logged_in():
                web_progress.emit("Step", step="login_success")
                logger.info("Logged in to Naukri using the saved session.")
                self._remember()
                return
            web_progress.emit("Step", step="session_expired")
            logger.info("The saved session has expired.")
        acc = self.cfg["account"]
        headless = bool(self.run_cfg.get("headless"))
        if not acc.get("manual_login") and acc.get("username") and acc.get("password"):
            if self._auto_login(acc) and self.logged_in():
                web_progress.emit("Step", step="login_success")
                self._remember()
                return
            if headless:
                web_progress.emit("Step", step="login_needed")
                raise NeedLogin("automatic Naukri login did not finish (wrong password, CAPTCHA or an OTP that could not be read "
                                "from your mailbox). Log in once in a visible window: python -m naukri_bot.run --login")
            logger.info("Automatic login did not finish (captcha / OTP?). Please complete it in the Chrome window.")
        elif headless:
            web_progress.emit("Step", step="login_needed")
            raise NeedLogin("not logged in to Naukri and headless mode has no window to log in. Log in ONCE with a visible "
                            "window: python -m naukri_bot.run --login   (afterwards headless runs reuse the login), "
                            "or save your Naukri username + password so the bot can log in itself.")
        else:
            go(self.d, LOGIN_URL, self.cfg)
            web_progress.emit("Step", step="login_manual")
            logger.info(">>> Please log in to Naukri in the Chrome window (one time only). Waiting up to %ss...",
                        self.run_cfg["login_wait_seconds"])
        end = time.time() + self.run_cfg["login_wait_seconds"]
        while time.time() < end:
            time.sleep(3)
            if self.logged_in():
                logger.info("Login detected.")
                time.sleep(2)
                self._remember()
                return
        raise NeedLogin("not logged in to Naukri - login was not completed in time")

    def _auto_login(self, acc: dict) -> bool:
        """Type username/password; if Naukri asks for an e-mailed code, read it from the mailbox. True = logged in."""
        web_progress.emit("Step", step="login_open")
        go(self.d, LOGIN_URL, self.cfg)
        web_progress.emit("Step", step="login_ready")
        web_progress.emit("Step", step="login_fields")
        if self.run_cfg.get("standard_browser"):
            from naukri_bot.login_dom import wait_for_form, allowed_login_origin
            web_progress.emit("Step", step="login_form_wait")
            u, p, result = wait_for_form(self.d, timeout=45)
            if result != "ready":
                web_progress.emit("LoginDiagnostic", reason=result)
                return False
            if not allowed_login_origin(self.d.current_url):
                web_progress.emit("LoginDiagnostic", reason="unexpected_origin")
                return False
            web_progress.emit("Step", step="login_form_ready")
        else:
            u = self.h.find("login_username", timeout=8)
            p = self.h.find("login_password", timeout=3)
            if not (u and p):
                web_progress.emit("Step", step="login_fields_missing")
                return self.logged_in()
        t_submit = time.time()
        human_click(self.d, u); human_type(u, acc["username"])
        human_sleep(self.run_cfg["delay_between_actions"])
        human_click(self.d, p); human_type(p, acc["password"])
        human_sleep(self.run_cfg["delay_between_actions"])
        web_progress.emit("Step", step="login_submit")
        btn = self.h.find("login_submit", timeout=3)
        if btn:
            human_click(self.d, btn)
        else:
            p.send_keys(Keys.ENTER)
        web_progress.emit("Step", step="login_wait")
        verify_tries = 0
        end = time.time() + 60
        while time.time() < end:
            time.sleep(2.5)
            if self.logged_in():
                return True
            text = page_text(self.d)[:2500]
            if WRONG_LOGIN_RE.search(text):
                web_progress.emit("Step", step="login_rejected")
                web_progress.emit("LoginDiagnostic", reason="rejected")
                logger.info("Naukri rejected the username/password. Fix them (Settings -> Naukri) and try again.")
                return False
            if verify_tries < 2 and verification.wants_verification(self.d):
                verify_tries += 1
                web_progress.emit("Step", step="verification")
                logger.info("Naukri asks for a verification code.")
                senders = (self.cfg.get("mail") or {}).get("naukri_senders") or []
                mb = self.mailbox
                if not verification.try_verify(self.d, self.cfg, mb, t_submit - 20, senders, "naukri.com"):
                    web_progress.emit("Step", step="verification_failed")
                    web_progress.emit("LoginDiagnostic", reason="verification_failed")
                    logger.info("  could not complete it from the mailbox (%s)",
                                getattr(mb, "error", "") or "no mailbox access, or the code goes to your phone")
                    return False
                web_progress.emit("Step", step="verification_done")
                end = time.time() + 30
        ok = self.logged_in()
        if not ok:
            web_progress.emit("LoginDiagnostic", reason="response_timeout")
        return ok

    # ================================================================== search + cards
    def collect_jobs(self, keyword: str, location: str, page: int) -> list[Job]:
        url = build_search_url(keyword, location, page, self.cfg)
        logger.info("Search: %r in %r page %d", keyword, location, page)
        web_progress.emit("Step", step="search_page")
        go(self.d, url, self.cfg)
        web_progress.emit("Step", step="search_loaded")
        human_scroll(self.d)
        cards = self.h.find_all("job_card", timeout=8)
        jobs: list[Job] = []
        for c in cards:
            try:
                t = self.h.find("card_title", root=c, timeout=1)
                if not t:
                    continue
                href = (t.get_attribute("href") or "").split("#")[0]
                if not href:
                    continue
                def txt(name):
                    e = self.h.find(name, root=c, timeout=0.3, heal=False)
                    return e.text.strip() if e else ""
                jobs.append(Job(id=job_id_from_url(href), url=href, title=(t.get_attribute("title") or t.text).strip(),
                                company=txt("card_company"), experience=txt("card_exp"), location=txt("card_loc")))
            except WebDriverException:
                continue
        web_progress.emit("PageCount", count=len(jobs))
        logger.info("  found %d jobs on this page", len(jobs))
        return jobs

    def prefilter(self, job: Job) -> str | None:
        """Cheap checks using only what the card shows. Returns a skip reason or None."""
        s = self.cfg["search"]
        t, c = job.title.lower(), job.company.lower()
        for w in s["skip_title_words"]:
            if re.search(rf"(?<![a-z0-9]){re.escape(w.lower())}(?![a-z0-9])", t):
                return f"title has '{w}'"
        for w in s["skip_company_words"]:
            if w.lower() in c:
                return f"company has '{w}'"
        if s["require_title_any"] and not any(w.lower() in t for w in s["require_title_any"]):
            return "title not in require_title_any"
        mn = min_required_experience(job.experience)
        if mn is not None and mn > s["max_required_min_experience"]:
            return f"needs {mn}+ yrs"
        return None

    # ================================================================== one job
    def process_job(self, job: Job) -> str:
        from naukri_bot import web_progress
        reason = self.prefilter(job)
        if reason:
            self.stats["skipped"] += 1
            web_progress.emit("Step", step="job_skipped")
            logger.info("- skip: %s @ %s (%s)", job.title, job.company, reason)
            self._log(self.failed_csv, job, "skipped", reason)
            web_progress.emit("Counts", **{k: self.stats[k] for k in ("applied", "skipped", "failed", "dry_run")})
            return "skipped"
        web_progress.emit("Step", step="job_open")
        logger.info("* %s @ %s [%s] %s", job.title, job.company, job.experience, job.location)
        list_handle = self.d.current_window_handle
        opened_tab = self._open_job_tab(job, list_handle)
        try:
            status, note = self._apply(job)
        except NeedLogin:
            raise
        except DailyLimit:
            self._log(self.failed_csv, job, "failed", "daily limit reached")
            raise
        except Exception as e:
            self.h.snapshot(f"error_{job.id}")
            status, note = "failed", f"{type(e).__name__}: {str(e)[:160]}"
        finally:
            self._back_to_list(list_handle, opened_tab)
        self.stats[status] += 1
        web_progress.emit("Step", step={"applied": "job_applied", "external": "job_external", "dry_run": "job_dry_run", "skipped": "job_skipped", "failed": "job_failed"}.get(status, "job_other"))
        web_progress.emit("Job", title=job.title, company=job.company, status=status,
                          note=note if status in ("failed", "skipped") else "")
        if status == "applied":
            self._log(self.applied_csv, job, "applied", note)
            logger.info("  APPLIED  ✓")
        elif status == "external":
            self._log(self.external_csv, job, "external", note)
            logger.info("  external site - saved link")
        elif status == "dry_run":
            logger.info("  [dry run] would apply")
        else:
            self._log(self.failed_csv, job, status, note)
            logger.info("  %s: %s", status, note)
        web_progress.emit("Counts", **{k: self.stats[k] for k in ("applied", "skipped", "failed", "dry_run")})
        return status

    def _open_job_tab(self, job: Job, list_handle: str) -> bool:
        """Click the card like a person would (opens a new tab); fall back to a direct visit."""
        before = set(self.d.window_handles)
        link = None
        try:
            for a in self.d.find_elements(By.CSS_SELECTOR, "a[href*='job-listings']"):
                if job.id and job.id in (a.get_attribute("href") or "") and a.is_displayed():
                    link = a
                    break
        except WebDriverException:
            pass
        if link is not None:
            human_click(self.d, link)
            time.sleep(random.uniform(1.5, 2.5))
            new = [h for h in self.d.window_handles if h not in before]
            if new:
                self.d.switch_to.window(new[0])
                return True
            if self.d.current_url.rstrip("/") != self.d.current_url:   # navigated in same tab
                pass
            if job.id in self.d.current_url:
                return False
        self.d.get(job.url)
        time.sleep(random.uniform(1.5, 2.5))
        return False

    def _back_to_list(self, list_handle: str, opened_tab: bool) -> None:
        try:
            if opened_tab:
                self.d.close()
                self.d.switch_to.window(list_handle)
            elif job_id_from_url(self.d.current_url) != "" and "job-listings" in self.d.current_url:
                self.d.back()
                time.sleep(1.5)
        except WebDriverException:
            handles = self.d.window_handles
            if handles:
                self.d.switch_to.window(handles[0])

    def _read_job_page(self, job: Job) -> None:
        human_sleep(self.run_cfg["delay_between_actions"])
        human_scroll(self.d, 2)
        t = self.h.find("job_title", timeout=6, heal=False)
        if t and not job.title:
            job.title = t.text.strip()
        c = self.h.find("job_company", timeout=1, heal=False)
        if c and not job.company:
            job.company = c.text.strip()
        desc = self.h.find("job_desc", timeout=3)
        job.description = desc.text.strip() if desc else ""

    def _apply(self, job: Job) -> tuple[str, str]:
        if "login" in self.d.current_url and "nlogin" in self.d.current_url:
            raise NeedLogin("redirected to login")
        text = page_text(self.d)
        if CLOSED_RE.search(text[:3000]):
            return "failed", "job closed / expired"
        self._read_job_page(job)
        s = self.cfg["search"]
        low = job.description.lower()
        for w in s["skip_description_words"]:
            if w.lower() in low:
                return "skipped", f"description has '{w}'"
        for w in s["skip_company_words"]:
            if w.lower() in job.company.lower():
                return "skipped", f"company has '{w}'"

        if self.h.find("already_applied", timeout=1, heal=False):
            return "skipped", "already applied"
        ext = self.h.find("external_button", timeout=1, heal=False)
        btn = self.h.find("apply_button", timeout=4, heal=False)
        if btn is None and ext is None:
            if CLOSED_RE.search(page_text(self.d)):
                return "failed", "job closed / expired"
            btn = self.h.find("apply_button", timeout=1, heal=True)      # layout changed? -> self-heal
        label = (btn.text if btn else "").strip().lower()
        if btn is not None and "applied" in label and "apply" not in label.replace("applied", ""):
            return "skipped", "already applied"
        if btn is None or "company site" in label:
            if ext is not None or (btn is not None and "company site" in label):
                if self.ext.enabled:
                    if self.run_cfg["dry_run"]:
                        return "dry_run", "would apply on company site"
                    return self._apply_external_click(job, ext if ext is not None else btn)
                if self.run_cfg["skip_external_apply"]:
                    return "external", self.d.current_url
            return "failed", "no Apply button found even after self-healing"
        if self.run_cfg["dry_run"]:
            return "dry_run", ""
        human_sleep(self.run_cfg["delay_between_actions"])
        before = set(self.d.window_handles)
        if not human_click(self.d, btn):
            return "failed", "could not click Apply"
        return self._after_apply_click(job, before)

    # ================================================================== company-site apply
    def _external_started(self, before: set) -> bool:
        """True when a click took us off Naukri (new tab, or this tab navigated to another site)."""
        try:
            if any(h not in before for h in self.d.window_handles):
                return True
            host = urlparse(self.d.current_url).netloc
        except WebDriverException:
            return False
        return bool(host) and "naukri.com" not in host and host != urlparse(HOME).netloc

    def _apply_external_click(self, job: Job, target) -> tuple[str, str]:
        job_handle = self.d.current_window_handle
        before = set(self.d.window_handles)
        human_sleep(self.run_cfg["delay_between_actions"])
        if not human_click(self.d, target):
            return "failed", "could not click 'Apply on company site'"
        time.sleep(random.uniform(2.0, 3.5))
        if not self._external_started(before):
            return "external", f"{self.d.current_url} | company-site button did not open anything"
        return self._go_external(job, job_handle, before)

    def _go_external(self, job: Job, job_handle: str, before: set) -> tuple[str, str]:
        """We are now (or in a new tab) on the company's website: let the external applier work, then come back."""
        logger.info("  -> company site: trying to apply there")
        try:
            new = [h for h in self.d.window_handles if h not in before]
            if new:
                self.d.switch_to.window(new[-1])
            res = self.ext.apply(job)
        finally:
            try:
                for h in list(self.d.window_handles):
                    if h not in before:
                        self.d.switch_to.window(h)
                        self.d.close()
                self.d.switch_to.window(job_handle)
                if "naukri.com" not in self.d.current_url and urlparse(self.d.current_url).netloc != urlparse(HOME).netloc:
                    self.d.get(job.url)                       # company site loaded in this very tab: go back to the job
                    time.sleep(1.5)
            except WebDriverException:
                handles = self.d.window_handles
                if handles:
                    self.d.switch_to.window(handles[0])
        if res.status == "applied":
            return "applied", f"company site: {res.domain}"
        return "external", f"{res.url} | {res.note}"

    # ================================================================== after clicking Apply
    def _state(self) -> str:
        if "nlogin" in self.d.current_url:
            return "login"
        text = page_text(self.d)
        if SUCCESS_RE.search(text):
            return "applied"
        if LIMIT_RE.search(text):
            return "limit"
        if self.h.find("chat_drawer", timeout=0.3, heal=False):
            return "chat"
        return "unknown"

    def _after_apply_click(self, job: Job, before: set | None = None) -> tuple[str, str]:
        end = time.time() + 9
        state = "unknown"
        job_handle = self.d.current_window_handle
        before = before if before is not None else set(self.d.window_handles)
        while time.time() < end:
            time.sleep(0.8)
            if self.ext.enabled and self._external_started(before):      # the "Apply" button sent us to the company site
                return self._go_external(job, job_handle, before)
            state = self._state()
            if state != "unknown":
                break
        if state == "login":
            raise NeedLogin("Naukri asked to log in again")
        if state == "limit":
            raise DailyLimit("Naukri apply limit reached")
        if state == "applied":
            return "applied", ""
        if state == "chat":
            return self._chatbot(job)
        # nothing recognisable happened: maybe new UI -> let the AI look at the page
        for _ in range(2):
            res = self.h.unstick(f"Apply to the job '{job.title}' at '{job.company}' and finish the application.")
            time.sleep(1.5)
            if res == "applied" or self._state() == "applied":
                return "applied", "confirmed after self-heal"
            if res == "blocked":
                return "failed", "blocked (AI read the page: cannot apply)"
            if self._state() == "chat":
                return self._chatbot(job)
        return "failed", "Apply clicked but no confirmation or questionnaire appeared"

    # ================================================================== chatbot questionnaire
    def _chatbot(self, job: Job) -> tuple[str, str]:
        seen_q: Counter = Counter()
        last_sig, stall, unsticks = None, 0, 0
        for _ in range(self.run_cfg["max_chat_steps"]):
            st = self._state()
            if st == "applied":
                return "applied", ""
            if st == "limit":
                raise DailyLimit("limit")
            if st == "login":
                raise NeedLogin("login")
            drawer = self.h.find("chat_drawer", timeout=2, heal=False)
            if drawer is None:
                time.sleep(2)
                return ("applied", "drawer closed, confirmation text seen") if self._state() == "applied" \
                    else ("failed", "questionnaire closed without confirmation")
            time.sleep(random.uniform(1.0, 2.0))         # let the bot "type"
            msgs = self.h.find_all("chat_message", root=drawer, timeout=2, heal=False)
            question = msgs[-1].text.strip() if msgs else ""
            options = self.h.find_all("chat_option", root=drawer, timeout=0.8, heal=False)
            inp = None if options else self.h.find("chat_text_input", root=drawer, timeout=0.8, heal=False)
            sig = (question, len(msgs), len(options), bool(inp))
            stall = stall + 1 if sig == last_sig else 0
            last_sig = sig
            if question:
                seen_q[question] += 1
            if stall >= 3 or (question and seen_q[question] >= 3):
                if unsticks >= 2:
                    return "failed", f"stuck on question: {question[:100]}"
                unsticks += 1
                res = self.h.unstick(f"Finish applying to '{job.title}' at '{job.company}'. The questionnaire seems stuck.",
                                     extra=f"Last bot question: {question}")
                if res == "applied" or self._state() == "applied":
                    return "applied", "confirmed after self-heal"
                if res == "blocked":
                    return "failed", "blocked per AI"
                stall = 0
                seen_q[question] = 0
                continue
            if options:
                ok = self._answer_options(question, options, job)
            elif inp is not None:
                ok = self._answer_text(question, inp, job)
            else:
                continue                                   # nothing to answer yet, wait
            if not ok:
                self.unanswered.append(question)
                return "failed", f"unanswered question: {question[:120]}"
            human_sleep(self.run_cfg["delay_between_actions"])
        return "failed", "too many questionnaire steps"

    def _send(self, drawer_el=None, fallback_el=None) -> None:
        send = self.h.find("chat_send", timeout=1.0, heal=False)
        if send:
            human_click(self.d, send)
        elif fallback_el is not None:
            fallback_el.send_keys(Keys.ENTER)

    def _answer_options(self, question: str, options, job: Job) -> bool:
        texts = [o.text.strip() for o in options]
        multi = False
        try:
            multi = bool(options[0].find_elements(By.CSS_SELECTOR, "input[type='checkbox']")) or \
                "select all" in question.lower() or "all that apply" in question.lower()
        except WebDriverException:
            pass
        ans = self.answerer.answer(question, texts, multi=multi, job_ctx=job.description)
        if not ans:
            return False
        picks = ans if isinstance(ans, list) else [ans]
        for p in picks:
            try:
                idx = texts.index(p)
            except ValueError:
                continue
            human_click(self.d, options[idx])
            time.sleep(random.uniform(0.4, 0.9))
        self._send()
        return True

    def _answer_text(self, question: str, inp, job: Job) -> bool:
        ans = self.answerer.answer(question, None, job_ctx=job.description)
        if not ans:
            return False
        human_click(self.d, inp)
        human_type(inp, str(ans))
        time.sleep(random.uniform(0.4, 0.9))
        self._send(fallback_el=inp)
        return True

    # ================================================================== run loop
    def _log(self, path: str, job: Job, status: str, note: str) -> None:
        self.seen.add(job.id)
        append_history(path, {"job_id": job.id, "title": job.title, "company": job.company, "location": job.location,
                              "experience": job.experience, "status": status, "note": note, "url": job.url})

    def _next_break(self) -> int:
        lo, hi = self.run_cfg["break_every_n_jobs"]
        return random.randint(int(lo), int(hi))

    def _maybe_break(self) -> None:
        self.since_break += 1
        if self.since_break >= self.break_after:
            secs = random.uniform(*map(float, self.run_cfg["break_seconds"]))
            logger.info("Taking a %d s break (looks more human).", secs)
            time.sleep(secs)
            self.since_break, self.break_after = 0, self._next_break()

    def limit_left(self) -> int:
        day = self.run_cfg["max_applies_per_day"] - applied_today(self.applied_csv)
        run = self.run_cfg["max_applies_per_run"] - self.stats["applied"]
        return min(day, run)

    def run_once(self) -> None:
        self.ensure_login()
        try:
            self._run_searches()
        finally:
            try:
                self._remember()            # cookies refresh while we browse: keep the newest ones
            except Exception:  # noqa: BLE001
                pass

    def _run_searches(self) -> None:
        s = self.cfg["search"]
        combos = [(k, l) for k in s["keywords"] for l in s["locations"]]
        if s.get("randomize_order"):
            random.shuffle(combos)
        for kw, loc in combos:
            for page in range(1, int(s["max_pages_per_search"]) + 1):
                if self.limit_left() <= 0:
                    logger.info("Apply limit for this run/day reached.")
                    return
                jobs = [j for j in self.collect_jobs(kw, loc, page) if j.id not in self.seen]
                if not jobs:
                    break
                for job in jobs:
                    if self.limit_left() <= 0:
                        logger.info("Apply limit for this run/day reached.")
                        return
                    try:
                        st = self.process_job(job)
                    except NeedLogin:
                        self.ensure_login(force=True)
                        continue
                    except DailyLimit:
                        logger.info("Naukri says the apply limit is reached - stopping for today.")
                        return
                    if st not in ("skipped",):
                        human_sleep(self.run_cfg["delay_between_jobs"])
                        self._maybe_break()
                    if self.cfg["run"]["stop_on_unanswered_question"] and self.unanswered:
                        return

    def summary(self) -> str:
        s = self.stats
        out = (f"Applied: {s['applied']} | external links saved: {s['external']} | skipped: {s['skipped']} | "
               f"failed: {s['failed']} | AI calls made by healing/answers: {self.h.ai.calls}")
        if self.h.healed_names:
            out += f"\nSelectors self-healed this run: {sorted(set(self.h.healed_names))}"
        if self.unanswered:
            out += "\nQuestions I could not answer (add facts to profile.extra_facts):\n  - " + "\n  - ".join(dict.fromkeys(self.unanswered))
        return out
