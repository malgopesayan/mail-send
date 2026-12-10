"""Apply on the COMPANY's own website (the "Apply on company site" button on Naukri).

How it works (every step is done by reading the page, not by hard-coded selectors):

  1. The page is downloaded: the rendered HTML is saved to  healing/external/<domain>/index.html
     (latest) plus a timestamped copy, and a compact "field digest" (every visible input / select /
     button / link with label, name, options and a stable CSS selector) is built from the live page.
  2. If this domain + page layout is already in the database (healing/domains.db) the stored
     playbook for that page is replayed WITHOUT calling the AI.
  3. Otherwise (or when the replay fails: site changed, selector missing, page did not advance) the
     page HTML + digest + the error go to the NVIDIA model, which understands the page and returns
     the next actions (click Apply, fill the form, upload the resume, press Submit...).
  4. Personal values are never invented: the AI refers to profile fields ({"profile": "email"}) or asks
     the Answerer ({"ask": "<question>"}), which only answers from your profile.
  5. A plan is stored in the database only AFTER it made the page advance, so a bad plan is never
     cached. The domain's whole path (careers -> form -> thank-you) is logged in `visits`/`domains.flow`.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlparse

from selenium.common.exceptions import (NoSuchWindowException, StaleElementReferenceException,
                                        WebDriverException)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select

from naukri_bot.ai import AIError
from naukri_bot.contact import is_phone_field, phone_value
from naukri_bot.browser import human_click, human_type, page_text, scroll_into_view
from naukri_bot.selfheal import trim_html
from naukri_bot.util import logger
from naukri_bot.verification import try_verify, wants_verification

SUCCESS_RE = re.compile(
    r"thank you for (applying|your application|submitting|your interest in)|application (has been |was |is )?(successfully )?"
    r"(received|submitted|sent|complete)|successfully (applied|submitted)|we('ve| have) received your application|"
    r"your application (has been|was) (received|submitted|sent)|submission (is )?complete|application complete", re.I)
ALREADY_RE = re.compile(r"already (applied|submitted)|you('ve| have) already applied|duplicate application", re.I)
CLOSED_RE = re.compile(r"no longer (accepting|available|open)|(job|position|role|posting|vacancy) (has )?(been )?(expired|closed|filled|removed)|"
                       r"this (job|position|role) is (closed|no longer)|page (you are looking for )?(not found|doesn.t exist)|404", re.I)
CAPTCHA_RE = re.compile(r"verify (that )?you are (a )?human|i.m not a robot|i am not a robot|are you a robot|complete the captcha|"
                        r"security check", re.I)
RISKY_RE = re.compile(
    r"log\s?out|sign\s?out|delete|deactivate|close account|\bpay\b|payment|checkout|purchase|buy now|subscribe|unsubscribe|"
    r"upgrade|premium|download|withdraw|sign in with|log in with|login with|continue with (google|linkedin|facebook|apple|microsoft)|"
    r"sign up with|apply with (linkedin|indeed|google)", re.I)
SUBMITISH_RE = re.compile(r"submit|next|continue|apply|send|save|review|proceed|finish|complete|done|register|sign up|create account|log ?in|sign ?in", re.I)
FINALISH_RE = re.compile(r"submit|apply|send application|finish|complete|done", re.I)

ATS_HOSTS = {
    "greenhouse": ["greenhouse.io"], "lever": ["lever.co"], "workday": ["myworkdayjobs.com", "workday.com"],
    "smartrecruiters": ["smartrecruiters.com"], "ashby": ["ashbyhq.com"], "workable": ["workable.com", "apply.workable"],
    "icims": ["icims.com"], "jobvite": ["jobvite.com"], "bamboohr": ["bamboohr.com"], "zoho": ["zohorecruit", "zoho.com"],
    "freshteam": ["freshteam.com"], "recruitee": ["recruitee.com"], "breezy": ["breezy.hr"], "taleo": ["taleo.net"],
    "successfactors": ["successfactors"], "oracle": ["oraclecloud.com"], "keka": ["keka.com"], "darwinbox": ["darwinbox"],
    "pinpoint": ["pinpointhq.com"], "teamtailor": ["teamtailor.com"], "personio": ["personio"],
}

# JS run in the page: numbers every visible interactive element (data-nb) and describes it.
DIGEST_JS = r"""
const MAX = arguments[0];
document.querySelectorAll('[data-nb]').forEach(e => e.removeAttribute('data-nb'));
const vis = (e) => { if (!e.getClientRects().length) return false; const s = getComputedStyle(e);
  return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0' && (e.offsetWidth > 0 || e.offsetHeight > 0); };
const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : s.replace(/([^\w-])/g, '\\$1');
const q = (v) => v.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
const unique = (s) => { try { return document.querySelectorAll(s).length === 1; } catch (e) { return false; } };
const clean = (t, n) => (t || '').replace(/\s+/g, ' ').trim().slice(0, n);
const labelOf = (e) => {
  let t = '';
  if (e.labels && e.labels.length) t = Array.from(e.labels).map(l => l.innerText).join(' ');
  if (!t && e.getAttribute('aria-labelledby')) t = e.getAttribute('aria-labelledby').split(' ').map(i => (document.getElementById(i) || {}).innerText || '').join(' ');
  if (!t) t = e.getAttribute('aria-label') || '';
  if (!t) { const l = e.closest('label'); if (l) t = l.innerText; }
  if (!t && !['button', 'a'].includes(e.tagName.toLowerCase()) && e.getAttribute('role') !== 'button') { let p = e.parentElement;
    for (let i = 0; i < 3 && p && !t; i++) {
      for (const lab of p.querySelectorAll('label, legend, [class*=label i], [class*=Label]')) {
        if (lab === e || lab.contains(e)) continue;
        if (lab.htmlFor && lab.htmlFor !== e.id) continue;            // that label belongs to another field
        if (lab.querySelector && lab.querySelector('input,select,textarea')) continue;
        t = lab.innerText; break; }
      p = p.parentElement; } }
  return clean(t, 160);
};
const stable = (e) => {
  const tag = e.tagName.toLowerCase();
  if (e.id && !/\d{4,}|[0-9a-f]{8,}/i.test(e.id) && unique('#' + esc(e.id))) return '#' + esc(e.id);
  for (const a of ['data-testid', 'data-test', 'data-qa', 'data-automation-id', 'name', 'aria-label', 'placeholder']) {
    const v = e.getAttribute(a);
    if (v && v.length < 80 && !/\d{5,}/.test(v)) { const s = tag + '[' + a + '="' + q(v) + '"]'; if (unique(s)) return s; }
  }
  if (e.type === 'radio' || e.type === 'checkbox') {
    const v = e.getAttribute('value'), nm = e.getAttribute('name');
    if (v && nm) { const s = tag + '[name="' + q(nm) + '"][value="' + q(v) + '"]'; if (unique(s)) return s; }
  }
  return '';
};
const sel = 'input,select,textarea,button,a[href],[role=button],[role=combobox],[role=radio],[role=checkbox],[role=option],[role=tab],[contenteditable=""],[contenteditable="true"]';
const out = []; let n = 0, anchors = 0;
for (const e of document.querySelectorAll(sel)) {
  if (out.length >= MAX) break;
  const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
  if (type === 'hidden' || type === 'submit' && false) continue;
  if (!(vis(e) || type === 'file')) continue;
  if (tag === 'a') { if (++anchors > 45) continue; if (!clean(e.innerText || e.getAttribute('aria-label'), 80)) continue; }
  n++; e.setAttribute('data-nb', String(n));
  const it = {ref: n, tag: tag};
  if (type) it.type = type;
  const role = e.getAttribute('role'); if (role) it.role = role;
  const nm = e.getAttribute('name'); if (nm) it.name = nm.slice(0, 60);
  const lab = labelOf(e); if (lab) it.label = lab;
  const fs = e.closest('fieldset'); if (fs && (type === 'radio' || type === 'checkbox')) { const lg = fs.querySelector('legend'); if (lg) it.group = clean(lg.innerText, 140); }
  if (!it.group && (type === 'radio' || role === 'radio')) { const rg = e.closest('[role=radiogroup]'); if (rg) it.group = clean(rg.getAttribute('aria-label') || rg.innerText, 140); }
  if (tag === 'button' || tag === 'a' || role === 'button' || role === 'option' || role === 'tab') it.text = clean(e.innerText || e.value || e.getAttribute('aria-label'), 80);
  const ph = e.getAttribute('placeholder'); if (ph) it.placeholder = ph.slice(0, 60);
  if (e.required || e.getAttribute('aria-required') === 'true') it.required = true;
  if (e.disabled) it.disabled = true;
  if (tag === 'select') it.options = Array.from(e.options).slice(0, 60).map(o => clean(o.text, 60));
  if (tag === 'select' && e.selectedIndex >= 0) it.value = clean(e.options[e.selectedIndex].text, 60);
  else if ((tag === 'input' || tag === 'textarea') && type !== 'password' && type !== 'file' && type !== 'radio' && type !== 'checkbox' && e.value) it.value = clean(e.value, 60);
  if (type === 'radio' || type === 'checkbox') { it.checked = !!e.checked; if (!it.label) it.label = clean(e.value, 60); }
  if (type === 'file') it.accept = (e.getAttribute('accept') || '').slice(0, 60);
  if (tag === 'a') { try { const u = new URL(e.href); it.href = (u.host + u.pathname).slice(0, 100); } catch (x) {} }
  const s = stable(e); if (s) it.sel = s;
  out.push(it);
}
return out;
"""

IFRAME_JS = "return Array.from(document.querySelectorAll('iframe')).map(f => f.src || '').filter(Boolean);"


# ---------------------------------------------------------------------------------- helpers
def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()



# Social/contact links must come from candidate data, never a generated answer.
_SOCIAL_HOSTS = {
    "linkedin": ("linkedin.com",),
    "github": ("github.com",),
    "facebook": ("facebook.com", "fb.com"),
    "twitter": ("twitter.com", "x.com"),
    "instagram": ("instagram.com",),
}
_SOCIAL_KEYS = {
    "linkedin": ("linkedin_url", "linkedin", "linkedin_profile"),
    "github": ("github_url", "github", "github_profile"),
    "facebook": ("facebook_url", "facebook"),
    "twitter": ("twitter_url", "x_url", "twitter", "x", "twitter_handle"),
    "instagram": ("instagram_url", "instagram"),
    "website": ("website_url", "portfolio_url", "personal_website", "website", "portfolio"),
}

def link_field(item: dict, label: str = "") -> str | None:
    """Identify URL fields from the actual control, not the AI's proposed question."""
    if item.get("tag") not in (None, "", "input", "textarea"):
        return None
    parts = [str(item.get(k) or "") for k in ("label", "name", "placeholder", "id", "sel")]
    parts.append(label or "")
    # Split camelCase identifiers before checking platform names.
    desc = " ".join(norm(re.sub(r"([a-z])([A-Z])", r"\1 \2", p)) for p in parts)
    for platform in ("linkedin", "github", "facebook", "instagram", "twitter"):
        if re.search(r"\b" + platform + r"\b", desc) or platform in desc.replace(" ", ""):
            return platform
    if re.search(r"\bx (?:profile|url|handle|link|formerly)\b", desc) or any(
            norm(p) == "x" for p in parts):
        return "twitter"
    if item.get("type") == "url" or re.search(r"\b(?:website|portfolio|url|social link|profile link)\b", desc):
        return "website"
    return None

def validated_profile_link(value, platform: str) -> str | None:
    value = str(value or "").strip()
    if not value or len(value) > 500 or re.search(r"\s", value):
        return None
    if not re.match(r"^https?://", value, re.I):
        if not re.match(r"^(?:www\.)?[a-z0-9.-]+\.[a-z]{2,}(?:/|$)", value, re.I):
            return None
        value = "https://" + value
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (parsed.scheme not in ("http", "https") or not host or "." not in host
                or parsed.username or parsed.password or parsed.port not in (None, 80, 443)):
            return None
    except ValueError:
        return None
    if platform == "website":
        # Generic URL fields must use explicit website/portfolio profile data.
        return value
    if not any(host == d or host.endswith("." + d) for d in _SOCIAL_HOSTS[platform]):
        return None
    path = parsed.path.rstrip("/")
    if platform == "linkedin":
        if not re.fullmatch(r"/in/[a-zA-Z0-9_%.-]+", path, re.I):
            return None
    elif platform in ("github", "twitter", "instagram"):
        if not re.fullmatch(r"/[a-zA-Z0-9_.-]+", path):
            return None
        if path.lower() in ("/home", "/login", "/signup", "/explore", "/settings", "/share", "/intent", "/search"):
            return None
    elif not path or path.lower() in ("/login", "/share", "/sharer", "/help"):
        return None
    return value

def candidate_link(profile: dict, platform: str, item: dict) -> str | None:
    """Prefer explicit profile data; otherwise accept one unambiguous social URL in candidate text."""
    for key in _SOCIAL_KEYS[platform]:
        raw = profile.get(key)
        value = validated_profile_link(raw, platform)
        if not value and platform == "twitter" and key == "twitter_handle" and re.fullmatch(r"@?[A-Za-z0-9_]{1,15}", str(raw or "")):
            value = "https://x.com/" + str(raw).lstrip("@")
        if value:
            break
    else:
        value = None
    if not value and platform != "website":
        candidates = set()
        for key in ("summary", "extra_facts"):
            for raw in re.findall(r'(?i)(?:https?://|www\.|(?:linkedin\.com|github\.com|facebook\.com|fb\.com|twitter\.com|x\.com|instagram\.com)/)[^\s<>"|,;]+', str(profile.get(key) or "")):
                valid = validated_profile_link(raw.rstrip(").]}"), platform)
                if valid:
                    candidates.add(valid)
        if len(candidates) == 1:
            value = candidates.pop()
    if value and platform == "twitter" and (str(item.get("placeholder") or "").strip() == "@" or "handle" in norm(item.get("label") or "")):
        handle = urlparse(value).path.strip("/")
        return handle if re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle) else None
    return value


def domain_of(url: str) -> str:
    try:
        h = urlparse(url).netloc.lower()
    except ValueError:
        h = ""
    return h[4:] if h.startswith("www.") else h


def detect_ats(domain: str, html: str = "") -> str:
    d = domain.lower()
    for name, hosts in ATS_HOSTS.items():
        if any(h in d for h in hosts):
            return name
    low = (html or "")[:200000].lower()
    for name, marks in {"workday": ["data-automation-id"], "greenhouse": ["boards.greenhouse.io", "grnhse"],
                        "lever": ["jobs.lever.co"], "zoho": ["zohorecruit"]}.items():
        if any(m in low for m in marks):
            return name
    return "custom"


def page_sig(url: str, items: list[dict]) -> str:
    """Stable fingerprint of 'which page/form is this' on a domain (path pattern + field set)."""
    path = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]{20,}|\d+", "N", urlparse(url).path.lower()).rstrip("/")
    # only data-entry fields count (button wording like "Submit"/"Send application" may change without the form changing)
    fields = sorted(f"{i.get('tag')}:{i.get('type', '')}:{norm(i.get('name') or i.get('label') or '')[:40]}"
                    for i in items if i.get("tag") in ("input", "select", "textarea")
                    and i.get("type") not in ("submit", "button", "image", "reset"))
    return f"{path or '/'}#{hashlib.md5('|'.join(fields).encode()).hexdigest()[:10]}"


def xp_lit(s: str) -> str:
    if "'" not in s:
        return f"'{s}'"
    if '"' not in s:
        return f'"{s}"'
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in s.split("'")) + ")"


@dataclass
class ExtResult:
    status: str          # applied | external (needs a human / could not finish) | failed
    note: str = ""
    domain: str = ""
    url: str = ""


# ---------------------------------------------------------------------------------- database
class DomainDB:
    """SQLite memory of every company domain: what ATS it is, how its pages look, what worked."""

    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path = path
        self.c = sqlite3.connect(path, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.executescript("""
        CREATE TABLE IF NOT EXISTS domains(
            domain TEXT PRIMARY KEY, ats TEXT, first_seen TEXT, last_seen TEXT, attempts INTEGER DEFAULT 0,
            successes INTEGER DEFAULT 0, failures INTEGER DEFAULT 0, last_status TEXT, last_note TEXT,
            flow TEXT, account_email TEXT, last_url TEXT);
        CREATE TABLE IF NOT EXISTS steps(
            id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT, sig TEXT, page_type TEXT, url_pattern TEXT,
            actions TEXT, ok_count INTEGER DEFAULT 0, fail_count INTEGER DEFAULT 0, last_error TEXT,
            updated TEXT, html_path TEXT, UNIQUE(domain, sig));
        CREATE TABLE IF NOT EXISTS visits(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, domain TEXT, step INTEGER, url TEXT, page_type TEXT,
            source TEXT, outcome TEXT, html_path TEXT, note TEXT);
        CREATE TABLE IF NOT EXISTS errors(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, domain TEXT, url TEXT, error TEXT, html_path TEXT);
        """)
        self.c.commit()

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def touch_domain(self, domain: str, ats: str, url: str) -> None:
        now = self._now()
        self.c.execute("INSERT OR IGNORE INTO domains(domain, ats, first_seen, last_seen, last_url) VALUES(?,?,?,?,?)",
                       (domain, ats, now, now, url))
        self.c.execute("UPDATE domains SET last_seen=?, last_url=?, ats=CASE WHEN ?!='custom' THEN ? ELSE ats END WHERE domain=?",
                       (now, url, ats, ats, domain))
        self.c.commit()

    def known_domain(self, domain: str):
        return self.c.execute("SELECT * FROM domains WHERE domain=?", (domain,)).fetchone()

    def get_step(self, domain: str, sig: str):
        r = self.c.execute("SELECT * FROM steps WHERE domain=? AND sig=?", (domain, sig)).fetchone()
        if not r:
            return None
        d = dict(r)
        try:
            d["actions"] = json.loads(d["actions"])
        except Exception:
            return None
        return d

    def save_step(self, domain: str, sig: str, page_type: str, url: str, actions: list, html_path: str) -> None:
        pattern = re.sub(r"\d+", "N", urlparse(url).path)
        self.c.execute(
            "INSERT INTO steps(domain, sig, page_type, url_pattern, actions, ok_count, fail_count, updated, html_path) "
            "VALUES(?,?,?,?,?,1,0,?,?) ON CONFLICT(domain, sig) DO UPDATE SET page_type=excluded.page_type, "
            "url_pattern=excluded.url_pattern, actions=excluded.actions, ok_count=1, fail_count=0, last_error=NULL, "
            "updated=excluded.updated, html_path=excluded.html_path",
            (domain, sig, page_type, pattern, json.dumps(actions, ensure_ascii=False), self._now(), html_path))
        self.c.commit()

    def step_ok(self, step_id: int) -> None:
        self.c.execute("UPDATE steps SET ok_count=ok_count+1, updated=? WHERE id=?", (self._now(), step_id))
        self.c.commit()

    def step_failed(self, step_id: int, err: str) -> None:
        self.c.execute("UPDATE steps SET fail_count=fail_count+1, last_error=?, updated=? WHERE id=?",
                       (err[:300], self._now(), step_id))
        self.c.commit()

    def log_visit(self, domain, step, url, page_type, source, outcome, html_path, note="") -> None:
        self.c.execute("INSERT INTO visits(ts, domain, step, url, page_type, source, outcome, html_path, note) VALUES(?,?,?,?,?,?,?,?,?)",
                       (self._now(), domain, step, url[:300], page_type, source, outcome, html_path, note[:300]))
        self.c.commit()

    def log_error(self, domain: str, url: str, error: str, html_path: str) -> None:
        self.c.execute("INSERT INTO errors(ts, domain, url, error, html_path) VALUES(?,?,?,?,?)",
                       (self._now(), domain, url[:300], error[:500], html_path))
        self.c.commit()

    def set_account(self, domain: str, email: str) -> None:
        self.c.execute("UPDATE domains SET account_email=? WHERE domain=?", (email, domain))
        self.c.commit()

    def run_finished(self, domain: str, status: str, note: str, flow: list[str], url: str) -> None:
        ok = status == "applied"
        self.c.execute(
            "UPDATE domains SET attempts=attempts+1, successes=successes+?, failures=failures+?, last_status=?, "
            "last_note=?, flow=?, last_url=?, last_seen=? WHERE domain=?",
            (1 if ok else 0, 0 if ok else 1, status, note[:300], " -> ".join(flow)[:500], url, self._now(), domain))
        self.c.commit()

    def list_domains(self) -> list[dict]:
        return [dict(r) for r in self.c.execute(
            "SELECT d.*, (SELECT COUNT(*) FROM steps s WHERE s.domain=d.domain) AS playbook_steps "
            "FROM domains d ORDER BY last_seen DESC")]

    def forget(self, domain: str) -> int:
        n = self.c.execute("DELETE FROM steps WHERE domain=?", (domain,)).rowcount
        self.c.commit()
        return n

    def close(self) -> None:
        try:
            self.c.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------------- the applier
class ExternalApplier:
    def __init__(self, driver, cfg: dict, ai, answerer):
        self.d = driver
        self.cfg = cfg
        self.xc = cfg["external"]
        self.p = cfg["profile"]
        self.ai = ai
        self.answerer = answerer
        self.enabled = bool(self.xc.get("enabled"))
        self.db = DomainDB(os.path.join(cfg["root"], self.xc.get("db_path", "healing/domains.db")))
        self.html_root = os.path.join(cfg["root"], self.xc.get("save_html_dir", "healing/external"))
        self.ai_calls = 0
        self.clicked_final = False
        self.mailbox = None                 # set by NaukriBot: reads e-mailed codes / confirmation links
        self._batch_ts = time.time()

    # ------------------------------------------------------------------ profile values
    def profile_value(self, key: str):
        p = self.p
        k = (key or "").strip().lower()
        full = f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()
        table = {
            "first_name": p.get("first_name"), "last_name": p.get("last_name"), "full_name": full, "name": full,
            "email": p.get("email"), "phone": p.get("phone"), "mobile": p.get("phone"),
            "current_city": p.get("current_city"), "city": p.get("current_city"), "location": p.get("current_city"),
            "current_company": p.get("current_company"), "current_role": p.get("current_role"),
            "total_experience_years": p.get("total_experience_years"), "experience": p.get("total_experience_years"),
            "current_ctc_lpa": p.get("current_ctc_lpa"), "expected_ctc_lpa": p.get("expected_ctc_lpa"),
            "current_ctc_rupees": int(float(p.get("current_ctc_lpa") or 0) * 100000) or None,
            "expected_ctc_rupees": int(float(p.get("expected_ctc_lpa") or 0) * 100000) or None,
            "notice_period_days": p.get("notice_period_days"), "education": p.get("education"),
            "headline": p.get("headline"), "summary": p.get("summary"), "skills": ", ".join(p.get("skills") or []),
            "preferred_locations": ", ".join(p.get("preferred_locations") or []),
        }
        v = table.get(k)
        if v in (None, "", 0) and k not in ("notice_period_days",):
            return None
        return str(v)

    def _secret(self) -> str | None:
        return (self.xc.get("account_password") or "").strip() or None

    def _can_register(self) -> bool:
        return bool(self.xc.get("create_accounts") and self._secret())

    # ------------------------------------------------------------------ page access
    def _settle(self, quiet: float = 0.8) -> None:
        end = time.time() + 12
        while time.time() < end:
            try:
                if self.d.execute_script("return document.readyState") == "complete":
                    break
            except WebDriverException:
                pass
            time.sleep(0.4)
        time.sleep(quiet)

    def _digest(self) -> list[dict]:
        try:
            items = self.d.execute_script(DIGEST_JS, int(self.xc.get("max_items", 140))) or []
        except WebDriverException as e:
            logger.info("  digest failed: %s", str(e)[:100])
            return []
        return [i for i in items if isinstance(i, dict)]

    def _state(self, items: list[dict]) -> str:
        vals = "|".join(f"{i.get('ref')}={i.get('value', '')}{'*' if i.get('checked') else ''}" for i in items if i.get("tag") != "a")
        t = page_text(self.d)[:4000]
        return hashlib.md5(f"{self.d.current_url}|{t}|{vals}".encode("utf-8", "ignore")).hexdigest()

    def _save_index(self, domain: str, html: str, step: int) -> str:
        """Download the page: healing/external/<domain>/index.html (latest) + timestamped copy."""
        d = os.path.join(self.html_root, re.sub(r"[^A-Za-z0-9_.-]+", "_", domain) or "unknown")
        os.makedirs(d, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        body = f"<!-- url: {self.d.current_url} -->\n{html}"
        path = os.path.join(d, f"{stamp}_s{step}.html")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
            with open(os.path.join(d, "index.html"), "w", encoding="utf-8") as f:
                f.write(body)
            old = sorted(x for x in os.listdir(d) if x != "index.html" and x.endswith(".html"))
            for x in old[:-12]:
                os.remove(os.path.join(d, x))
        except OSError as e:
            logger.info("  could not save index.html: %s", e)
        return path

    def _enter_ats_iframe(self, items: list[dict]) -> bool:
        """Careers pages often embed the real form (Greenhouse, Lever...) in an iframe -> open that address directly."""
        if sum(1 for i in items if i.get("tag") in ("input", "textarea", "select")) >= 3:
            return False
        try:
            srcs = self.d.execute_script(IFRAME_JS) or []
        except WebDriverException:
            return False
        for s in srcs:
            dom = domain_of(s)
            if any(h in dom for hosts in ATS_HOSTS.values() for h in hosts):
                logger.info("  form is embedded from %s - opening it directly", dom)
                try:
                    self.d.get(s)
                    return True
                except WebDriverException:
                    return False
        return False

    def _adopt_new_tab(self, before: set) -> bool:
        new = [h for h in self.d.window_handles if h not in before]
        if new:
            self.d.switch_to.window(new[-1])
            return True
        return False

    # ------------------------------------------------------------------ AI planning
    def _plan(self, job, url: str, items: list[dict], html: str, history: list[str], error: str,
              failed_actions: list | None, known: list | None, domain: str, step: int) -> dict:
        self.ai_calls += 1
        reg = "ALLOWED (use the profile email and {\"secret\": \"password\"} as the password)" if self._can_register() \
            else "NOT ALLOWED - if the site needs an account/login/registration first, return page_type \"login\" or \"register\" with NO actions"
        acct = self.db.known_domain(domain)
        acct_note = f"\nAn account was created earlier on this site with {acct['account_email']}." if acct and acct["account_email"] else ""
        digest = json.dumps(items, separators=(",", ":"), ensure_ascii=False)
        system = (
            "You operate a real browser to submit a job application on a COMPANY's own careers website for a job seeker. "
            "You see the page two ways: FIELDS (numbered interactive elements - reference them by `ref`) and the cleaned HTML. "
            "Decide the next batch of actions on THIS page only.\n"
            "Rules:\n"
            "- If this is a job-description/careers page, click its Apply / Apply now / Apply for this job button or link.\n"
            "- Dismiss cookie banners with Accept/Close if they block the page.\n"
            "- Fill every required field and every field you can answer from the profile. Skip optional fields you cannot answer.\n"
            "- NEVER invent facts. Personal values must come from the profile: use value {\"profile\": \"<key>\"} with keys "
            "first_name,last_name,full_name,email,phone,current_city,current_company,current_role,total_experience_years,"
            "current_ctc_lpa,expected_ctc_lpa,current_ctc_rupees,expected_ctc_rupees,notice_period_days,education,headline,summary,skills. "
            "For any question/free-text/dropdown that is not a plain profile key use {\"ask\": \"<the question text exactly>\"} - a separate "
            "answerer will answer it from the profile (for dropdowns it picks one of the field's options). Use {\"text\": \"...\"} only for "
            "non-personal text and {\"option\": \"<exact option text>\"} for a dropdown when the choice is obvious.\n"
            "- Social links (LinkedIn, GitHub, Facebook, X/Twitter, Instagram, website/portfolio): never insert a summary, biography or invented link. Use only a candidate-provided URL; skip missing optional links.\n"
            "- Resume/CV file input: do \"upload_resume\" (no value). Cover letter upload: skip unless required.\n"
            "- Required consent / privacy / terms checkbox: check it (do \"check\"). Leave marketing/newsletter opt-ins unchecked.\n"
            "- When all fields on the page are filled, the LAST action must be the click on Submit / Next / Continue / Apply.\n"
            "- Radio groups: click the option that fits the profile. Custom dropdowns: click to open, and finish in the next step.\n"
            "- Never use: logout, delete, payment, subscribe, download, 'sign in with Google/LinkedIn/...'.\n"
            f"- Account creation: {reg}.\n"
            "- CAPTCHA / 'verify you are human' / email or OTP verification you cannot do: return that page_type with NO actions.\n"
            "- At most 18 actions. Use `ref` numbers from FIELDS exactly.\n"
            "Return ONLY JSON: {\"page_type\": \"job_description|login|register|application_form|multi_step_form|captcha|"
            "otp_or_email_verification|success|closed|error|other\", \"summary\": \"<one line>\", \"actions\": "
            "[{\"do\": \"click|type|select|check|upload_resume|press_enter\", \"ref\": <number>, \"value\": <value object, for "
            "type/select only>, \"why\": \"<short>\"}]}. page_type \"success\" only if the page clearly confirms the application was submitted.")
        parts = [f"GOAL: apply for '{job.title}' at '{job.company}'. Page {step}. URL: {url}{acct_note}",
                 f"CANDIDATE PROFILE:\n{self.answerer.brief()}"]
        if history:
            parts.append("WHAT HAS HAPPENED SO FAR:\n- " + "\n- ".join(history[-8:]))
        if error:
            parts.append("!! THE PREVIOUS ATTEMPT FAILED: " + error +
                         "\nThe page was downloaded again just now - FIELDS/HTML below are its CURRENT state. Fix the plan." +
                         (f"\nActions that failed: {json.dumps(failed_actions)[:1500]}" if failed_actions else ""))
        elif known:
            parts.append("A stored plan for this page exists but is being re-checked: " + json.dumps(known)[:1500])
        parts.append(f"VISIBLE TEXT (truncated):\n{page_text(self.d)[:2500]}")
        parts.append(f"FIELDS:\n{digest}")
        parts.append(f"PAGE HTML (cleaned):\n{trim_html(html, int(self.xc.get('html_chars', 30000)))}")
        try:
            data = self.ai.ask_json("\n\n".join(parts), system=system, max_tokens=int(self.xc.get("plan_tokens", 2500)))
        except AIError as e:
            logger.info("  AI planning failed: %s", e)
            return {"page_type": "error", "actions": [], "summary": f"AI error {e}"}
        return self._clean_plan(data)

    @staticmethod
    def _clean_plan(data) -> dict:
        if isinstance(data, list):
            data = {"actions": data}
        if not isinstance(data, dict):
            return {"page_type": "error", "actions": [], "summary": "unparseable"}
        alias = {"fill": "type", "input": "type", "enter": "type", "write": "type", "choose": "select", "pick": "select",
                 "dropdown": "select", "tick": "check", "upload": "upload_resume", "upload_cv": "upload_resume",
                 "attach": "upload_resume", "submit": "click", "press": "press_enter", "tap": "click"}
        acts = []
        for a in data.get("actions") or []:
            if not isinstance(a, dict):
                continue
            do = str(a.get("do", "")).lower().strip()
            do = alias.get(do, do)
            if do not in ("click", "type", "select", "check", "upload_resume", "press_enter"):
                continue
            ref = a.get("ref")
            try:
                ref = int(ref) if ref is not None else None
            except (TypeError, ValueError):
                ref = None
            val = a.get("value")
            if isinstance(val, str):
                val = {"text": val}
            elif not isinstance(val, dict):
                val = None
            acts.append({"do": do, "ref": ref, "sel": a.get("selector") or a.get("sel"), "value": val,
                         "why": str(a.get("why", ""))[:100]})
        return {"page_type": str(data.get("page_type", "other")).lower(), "summary": str(data.get("summary", ""))[:200],
                "actions": acts[:18]}

    # ------------------------------------------------------------------ running actions
    def _find_item(self, act: dict, items: list[dict]):
        ref = act.get("ref")
        if ref is not None:
            for it in items:
                if it.get("ref") == ref:
                    return it
        sel = act.get("sel")
        if sel:
            for it in items:
                if it.get("sel") == sel:
                    return it
        lab = norm(act.get("label") or "")
        if lab:
            for it in items:
                if norm(it.get("label") or it.get("text") or "") == lab and it.get("tag") == act.get("tag") \
                        and it.get("type", "") == act.get("type", ""):
                    return it
        return None

    def _element(self, item: dict | None, act: dict):
        if item is not None:
            for css in (f"[data-nb='{item.get('ref')}']", item.get("sel") or ""):
                if not css:
                    continue
                try:
                    els = self.d.find_elements(By.CSS_SELECTOR, css)
                except WebDriverException:
                    continue
                if els:
                    return els[0]
        sel = act.get("sel")
        if sel and not str(sel).startswith("[data-nb"):
            try:
                els = self.d.find_elements(By.CSS_SELECTOR, sel)
                if els:
                    return els[0]
            except WebDriverException:
                pass
        return None

    def _value(self, spec, item: dict, act_label: str):
        """-> (value | None). None = nothing to put here (skip)."""
        if not isinstance(spec, dict):
            return None
        if spec.get("profile"):
            return self.profile_value(str(spec["profile"]))
        if "secret" in spec:
            return self._secret()
        if spec.get("ask"):
            opts = item.get("options") or None
            if opts:
                opts = [o for o in opts if o and not re.match(r"^(select|choose|--)", o.strip(), re.I)]
            q = str(spec["ask"])
            ans = self.answerer.answer(q, opts)
            return None if ans is None else (", ".join(ans) if isinstance(ans, list) else str(ans))
        if spec.get("option") is not None:
            return str(spec["option"])
        if spec.get("text") is not None:
            return str(spec["text"])
        return None

    def _do(self, act: dict, items: list[dict]):
        """Run one action. Returns (ok, error, detail) where detail is the storable action."""
        item = self._find_item(act, items)
        el = self._element(item, act)
        if el is None and item is not None:                 # DOM re-rendered mid-batch: re-read the page once
            fresh = self._digest()
            item2 = self._find_item({**act, "ref": None, "sel": item.get("sel"), "label": item.get("label") or item.get("text"),
                                     "tag": item.get("tag"), "type": item.get("type", "")}, fresh)
            el = self._element(item2, act)
            item = item2 or item
        if el is None:
            return False, f"element not found (ref={act.get('ref')}, sel={act.get('sel')}, label={act.get('label')})", None
        item = item or {}
        kind = act["do"]
        label = item.get("label") or item.get("text") or act.get("label") or ""
        if kind in ("type", "select", "check", "upload_resume") and item.get("tag") in ("button", "a"):
            return False, f"cannot {kind} on a {item.get('tag')} ('{label[:40]}'); use click", None
        try:
            vis_text = " ".join(filter(None, [el.text, el.get_attribute("aria-label"), el.get_attribute("value") if kind == "click" else "",
                                             el.get_attribute("href") or ""]))
        except WebDriverException:
            vis_text = label
        if kind == "click" and (RISKY_RE.search(vis_text) or RISKY_RE.search(label)):
            return False, f"refused risky click on '{(vis_text or label)[:60]}'", None
        href = (el.get_attribute("href") or "") if kind == "click" else ""
        if href.lower().startswith(("mailto:", "tel:", "javascript:")):
            return False, f"refused link {href[:40]}", None
        store = {"do": kind, "sel": item.get("sel") or act.get("sel") or "", "label": label, "tag": item.get("tag") or act.get("tag", ""),
                 "type": item.get("type", act.get("type", "")), "value": act.get("value")}
        try:
            if kind == "click":
                before_handles = set(self.d.window_handles)
                human_click(self.d, el)
                if FINALISH_RE.search(label or vis_text or ""):
                    self.clicked_final = True
                time.sleep(0.9)
                self._adopt_new_tab(before_handles)
            elif kind == "check":
                if not el.is_selected():
                    human_click(self.d, el)
            elif kind == "press_enter":
                el.send_keys(Keys.ENTER)
            elif kind == "upload_resume":
                path = os.path.expanduser(self.p.get("resume_path") or "")
                if not path or not os.path.isfile(path):
                    return False, f"resume file not found: {path or '(resume_path empty in user_config.json)'}", None
                el.send_keys(path)
                time.sleep(1.5)
            elif kind in ("type", "select"):
                # Inspect live control attributes too, including replayed or stale AI plans.
                field = dict(item)
                if kind == "type":
                    field["tag"] = el.tag_name.lower()
                    for attr in ("type", "name", "id", "placeholder", "aria-label", "maxlength"):
                        live = el.get_attribute(attr)
                        if live:
                            if attr == "aria-label":
                                field["label"] = " ".join(filter(None, [field.get("label"), live]))
                            else:
                                field[attr] = live
                platform = link_field(field, label) if kind == "type" else None
                phone = kind == "type" and not platform and is_phone_field(field)
                val = (candidate_link(self.p, platform, field) if platform else
                       phone_value(self.p.get("phone"), field) if phone else self._value(act.get("value"), item, label))
                if phone and val is None:
                    if field.get("required") or el.get_attribute("required") or el.get_attribute("aria-required") == "true":
                        return False, "Required mobile number missing or incompatible; set it in Naukri settings", None
                    return True, "", None
                if phone:
                    store["value"] = {"profile": "phone"}
                if platform and val is None:
                    if field.get("required") or el.get_attribute("required") or el.get_attribute("aria-required") == "true":
                        return False, f"required {platform} link missing from candidate profile; needs manual input", None
                    logger.info("    - skip '%s' (no verified candidate link)", label[:50])
                    return True, "", None
                if platform:
                    # Replays re-read candidate data, never cache a personal URL or a bad AI value.
                    store["value"] = {"profile": platform + "_url"}
                if val is None:
                    logger.info("    - skip '%s' (no value in profile)", label[:50])
                    return True, "", None
                if not platform and not phone and (act.get("value") or {}).get("secret") is not None:
                    store["value"] = {"secret": "password"}
                    self.db.set_account(domain_of(self.d.current_url), self.p.get("email", ""))
                if kind == "select":
                    self._select(el, item, val)
                else:
                    scroll_into_view(self.d, el)
                    if len(val) > 90 or el.tag_name.lower() == "textarea":
                        try:
                            el.clear()
                        except WebDriverException:
                            pass
                        el.send_keys(val)
                    else:
                        human_click(self.d, el)
                        human_type(el, val)
                shown = "[mobile number]" if phone else "[candidate link]" if platform else ("***" if (act.get("value") or {}).get("secret") is not None else val[:40])
                logger.info("    %s '%s' = %s", kind, label[:40], shown)
            return True, "", store
        except StaleElementReferenceException:
            return False, f"element went stale ({label[:40]})", None
        except WebDriverException as e:
            return False, f"{type(e).__name__} on '{label[:40]}': {str(e).splitlines()[0][:100]}", None

    def _select(self, el, item: dict, val: str) -> None:
        if el.tag_name.lower() == "select":
            s = Select(el)
            try:
                s.select_by_visible_text(val)
                return
            except WebDriverException:
                pass
            want = norm(val)
            for o in s.options:
                if norm(o.text) == want or (want and want in norm(o.text)):
                    s.select_by_visible_text(o.text)
                    return
            raise WebDriverException(f"option '{val}' not in dropdown")
        human_click(self.d, el)                              # custom dropdown / combobox
        time.sleep(0.6)
        lit = xp_lit(val)
        for xp in (f"//*[@role='option' or self::li or self::option][normalize-space(.)={lit}]",
                   f"//*[@role='option' or self::li][contains(normalize-space(.), {lit})]"):
            for cand in self.d.find_elements(By.XPATH, xp):
                try:
                    if cand.is_displayed():
                        human_click(self.d, cand)
                        return
                except WebDriverException:
                    continue
        try:
            el.send_keys(val)
            time.sleep(0.6)
            el.send_keys(Keys.ENTER)
        except WebDriverException:
            raise WebDriverException(f"could not choose '{val}'")

    def _run_actions(self, actions: list[dict], items: list[dict]):
        """-> (ok, error, done, stored_actions, submitish)"""
        done, stored, submitish = 0, [], False
        for act in actions:
            url0, handles0 = self.d.current_url, set(self.d.window_handles)
            # If the planner missed a mobile field, fill it before the submit/continue click.
            target = self._find_item(act, items) or {}
            if act.get("do") == "click" and SUBMITISH_RE.search(target.get("label") or target.get("text") or act.get("label") or ""):
                for field in items:
                    if not is_phone_field(field) or field.get("disabled"):
                        continue
                    el = self._element(field, {})
                    if el is None or not el.is_displayed() or not el.is_enabled() or el.get_attribute("value"):
                        continue
                    fill = {"do": "type", "ref": field.get("ref"), "sel": field.get("sel"), "value": {"profile": "phone"}}
                    ok, err, saved = self._do(fill, items)
                    if not ok:
                        return False, err, done, stored, submitish
                    if saved:
                        stored.append(saved)
            ok, err, store = self._do(act, items)
            if not ok:
                return False, err, done, stored, submitish
            done += 1
            if store:
                stored.append(store)
                if store["do"] == "click" and SUBMITISH_RE.search(store.get("label") or ""):
                    submitish = True
            if act["do"] == "click" and (self.d.current_url != url0 or set(self.d.window_handles) != handles0):
                break                                          # page changed - rest of the batch is stale
            if act["do"] == "click":
                time.sleep(0.5)
        return True, "", done, stored, submitish

    # ------------------------------------------------------------------ main loop
    def apply(self, job) -> ExtResult:
        if not self.enabled:
            return ExtResult("external", "company-site apply disabled", "", self.d.current_url)
        try:
            return self._apply(job)
        except NoSuchWindowException:
            return ExtResult("external", "browser tab was closed during company-site apply", "", "")
        except Exception as e:                                  # never let one site kill the whole run
            logger.info("  company-site apply crashed: %s: %s", type(e).__name__, str(e)[:150])
            try:
                self.db.log_error(domain_of(self.d.current_url), self.d.current_url, f"{type(e).__name__}: {e}", "")
            except Exception:
                pass
            return ExtResult("external", f"error: {type(e).__name__}: {str(e)[:120]}", "", self._url())

    def _verify_by_mail(self, domain: str) -> bool:
        """The site wants an e-mailed code or link: read it from the mailbox. True = something was entered/opened."""
        try:
            how = try_verify(self.d, self.cfg, self.mailbox, self._batch_ts - 30, None, domain.split(":")[0])
        except WebDriverException as exc:
            logger.info("  verification step failed: %s", str(exc)[:100])
            return False
        if how:
            logger.info("  [%s] e-mail verification done (%s)", domain, how)
        return bool(how)

    def _url(self) -> str:
        try:
            return self.d.current_url
        except WebDriverException:
            return ""

    def _finish(self, domain: str, status: str, note: str, flow: list[str]) -> ExtResult:
        url = self._url()
        if domain:
            self.db.run_finished(domain, status, note, flow, url)
        logger.info("  company site %s -> %s (%s)", domain, status, note[:100])
        return ExtResult(status, note, domain, url)

    def _apply(self, job) -> ExtResult:
        t0 = time.time()
        self.ai_calls, self.clicked_final = 0, False
        max_steps = int(self.xc.get("max_steps", 14))
        flow: list[str] = []
        history: list[str] = []
        states: Counter = Counter()
        heals: Counter = Counter()
        pending = None                    # a batch awaiting proof that it moved the page forward
        last_err, failed_actions = "", None
        first_domain = ""
        verify_tries = 0
        self._batch_ts = t0
        for step in range(1, max_steps + 1):
            if time.time() - t0 > float(self.xc.get("max_seconds", 300)):
                return self._finish(first_domain, "external", "time limit on company site", flow)
            self._settle()
            items = self._digest()
            if self._enter_ats_iframe(items):
                self._settle()
                items = self._digest()
            url = self._url()
            domain = domain_of(url)
            first_domain = first_domain or domain
            if not domain:
                return self._finish(first_domain, "external", "company page did not load", flow)
            if any(domain == s or domain.endswith("." + s) for s in self.xc.get("skip_domains", [])):
                return self._finish(domain, "external", f"domain {domain} is on skip_domains (needs its own login)", flow)
            html = self.d.page_source
            text = page_text(self.d)
            html_path = self._save_index(domain, html, step)
            ats = detect_ats(domain, html)
            self.db.touch_domain(domain, ats, url)
            sig = page_sig(url, items)
            st = self._state(items)

            # -- did the previous batch work?
            advanced = pending is None or pending["sig"] != sig
            if pending and not advanced and pending["submit"] and not SUCCESS_RE.search(text):
                err = "page did not advance after the stored plan" if pending.get("step_id") else \
                    "page did not advance after the actions (look for validation messages in VISIBLE TEXT)"
                if pending.get("step_id"):
                    self.db.step_failed(pending["step_id"], err)
                self.db.log_error(domain, url, err, html_path)
                last_err, failed_actions = err, pending["raw"]
                pending = None
            elif pending and (advanced or SUCCESS_RE.search(text)) and pending["submit"]:
                if pending.get("step_id"):
                    self.db.step_ok(pending["step_id"])
                else:
                    self.db.save_step(pending["domain"], pending["sig"], pending["page_type"], pending["url"],
                                      pending["stored"], pending["html_path"])
                    logger.info("  saved playbook for %s (%s)", pending["domain"], pending["sig"])
                pending = None
                last_err, failed_actions = "", None
            elif pending and advanced:
                pending = None                                  # partial batch on a page we have left: discard

            states[st] += 1
            if states[st] >= 3:
                return self._finish(domain, "external", "stuck on the same page (no progress)", flow)

            # -- terminal states
            if self.clicked_final and SUCCESS_RE.search(text):
                self.db.log_visit(domain, step, url, "success", "text", "applied", html_path)
                if pending and pending["submit"]:
                    pass
                flow.append("success")
                return self._finish(domain, "applied", f"submitted on {domain}", flow)
            if ALREADY_RE.search(text[:3000]):
                flow.append("already_applied")
                return self._finish(domain, "external", "already applied on company site", flow)
            if CLOSED_RE.search(text[:600]) and len(items) < 6:
                flow.append("closed")
                return self._finish(domain, "external", "job closed / page not found on company site", flow)
            if CAPTCHA_RE.search(text[:4000]) and len(items) < 12:
                flow.append("captcha")
                return self._finish(domain, "external", "CAPTCHA - needs you (link saved)", flow)

            # -- 0) "enter the code we e-mailed you": read it from the mailbox (no AI, no guessing)
            if self.mailbox is not None and self.mailbox.enabled and verify_tries < 2 and len(items) < 25 \
                    and wants_verification(self.d):
                verify_tries += 1
                if self._verify_by_mail(domain):
                    flow.append("mail_verified")
                    history.append(f"page {step}: entered the e-mailed code / opened the confirmation link")
                    continue

            # -- 1) known playbook for this domain+page: replay without the AI
            known = self.db.get_step(domain, sig)
            source = "db"
            plan = None
            if known and known["fail_count"] < 3 and not last_err:
                logger.info("  [%s] replaying stored playbook (%d actions)", domain, len(known["actions"]))
                acts = [{**a, "ref": None} for a in known["actions"]]
                ok, err, done, stored, submitish = self._run_actions(acts, items)
                if ok and done:
                    history.append(f"page {step}: replayed stored playbook")
                    self.db.log_visit(domain, step, url, known["page_type"], "db", "ok", html_path)
                    flow.append(known["page_type"] or "page")
                    pending = {"sig": sig, "submit": submitish, "step_id": known["id"], "raw": acts, "domain": domain}
                    continue
                self.db.step_failed(known["id"], err or "no action ran")
                self.db.log_error(domain, url, f"stored playbook failed: {err}", html_path)
                logger.info("  stored playbook failed (%s) -> re-reading the page with the AI", err[:100])
                last_err, failed_actions = f"stored playbook failed: {err}", acts
                self._settle(0.5)                                # page may have partly changed: download again
                items = self._digest()
                html = self.d.page_source
                html_path = self._save_index(domain, html, step)

            # -- 2) ask the AI
            if not self.ai.enabled:
                return self._finish(domain, "external", "AI is off - cannot understand the company page", flow)
            if self.ai_calls >= int(self.xc.get("max_ai_calls_per_site", 10)):
                return self._finish(domain, "external", "AI call budget for this site used up", flow)
            heals[sig] += 1
            if heals[sig] > int(self.xc.get("max_heal_per_step", 3)):
                return self._finish(domain, "external", f"could not get past this page: {last_err[:150]}", flow)
            logger.info("  [%s] asking NVIDIA to understand the page (%s%s)", domain, ats, ", fixing: " + last_err[:70] if last_err else "")
            plan = self._plan(job, url, items, html, history, last_err, failed_actions,
                              known["actions"] if known else None, domain, step)
            ptype = plan["page_type"]
            self.db.log_visit(domain, step, url, ptype, "ai", "planned", html_path, plan.get("summary", ""))
            flow.append(ptype)
            history.append(f"page {step} ({ptype}): {plan.get('summary', '')}")
            if ptype == "success" and self.clicked_final:
                return self._finish(domain, "applied", f"submitted on {domain} (AI confirmed)", flow)
            if ptype == "otp_or_email_verification" and verify_tries < 2:
                verify_tries += 1
                if self._verify_by_mail(domain):
                    flow.append("mail_verified")
                    history.append(f"page {step}: entered the e-mailed code / opened the confirmation link")
                    continue
            if ptype in ("captcha", "otp_or_email_verification"):
                return self._finish(domain, "external", f"{ptype.replace('_', ' ')} - needs you (link saved)", flow)
            if ptype in ("login", "register") and not plan["actions"]:
                return self._finish(domain, "external", f"site needs an account ({ptype}) - set external.create_accounts to automate", flow)
            if ptype == "closed" and not plan["actions"]:
                return self._finish(domain, "external", "job closed on company site", flow)
            if not plan["actions"]:
                last_err, failed_actions = "the AI returned no actions for this page", None
                continue
            self._batch_ts = time.time()
            ok, err, done, stored, submitish = self._run_actions(plan["actions"], items)
            if not ok:
                self.db.log_error(domain, url, err, html_path)
                last_err, failed_actions = err, plan["actions"]
                logger.info("  action failed: %s", err[:120])
                pending = None
                continue
            last_err, failed_actions = "", None
            if pending and pending["sig"] == sig and not pending["submit"]:
                pending["stored"] += stored
                pending["submit"] = submitish
                pending["raw"] += plan["actions"]
            else:
                pending = {"sig": sig, "submit": submitish, "stored": stored, "page_type": ptype, "url": url,
                           "html_path": html_path, "domain": domain, "raw": plan["actions"]}
        return self._finish(first_domain, "external", f"gave up after {max_steps} pages", flow)
