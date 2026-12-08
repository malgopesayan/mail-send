"""
Configuration for the Naukri auto-applier.

Standalone mode: everything lives in user_config.json (edit it by hand).
Linked mode (`--uid` / `--email`): bridge.py builds the same dict from the mail-send user (Firestore).
Any key you leave out falls back to the defaults below. Environment variables override secrets:
    NVIDIA_API_KEY, NAUKRI_USERNAME, NAUKRI_PASSWORD, NAUKRI_IMAP_PASSWORD
"""
import copy
import json
import os

ROOT = os.path.dirname(os.path.abspath(__file__))
USER_CONFIG_PATH = os.path.join(ROOT, "user_config.json")
# Per-user working data (Chrome profile, saved session, CSV history, healing files, logs) lives under
# DATA_HOME/<profile name>/ so several people can use one machine without sharing a Naukri login.
DATA_HOME = os.environ.get("NAUKRI_BOT_HOME") or os.path.join(os.path.expanduser("~"), ".naukri-bot")

DEFAULTS = {
    "account": {
        "username": "",
        "password": "",
        # True  = you log in by hand ONCE in the Chrome window the bot opens; the session is
        #         kept in the bot's own Chrome profile so you are not asked again. Safest
        #         (no scripted password typing, no captcha trouble).
        # False = the bot types username/password for you when logged out.
        "manual_login": True,
        # Remember the login between runs. After every successful login the Naukri cookies are also saved to
        # <data dir>/session.json (owner-only file) and put back automatically if Chrome lost them, so after
        # ONE login you are not asked again. Turn off to never write a session file.
        "remember_session": True,
        "session_max_age_days": 30,     # ignore a saved session older than this
    },
    # Verification codes (OTP / "confirm your email") are read from your mailbox so a login or sign-up
    # can continue without you. Only mail that arrived AFTER the bot asked for the code is considered.
    "mail": {
        "enabled": True,
        # "gmail_api" = the Gmail account connected in mail-send (needs the read permission, see README),
        # "imap"      = any mailbox via IMAP + an app password (works standalone, no mail-send needed),
        # "auto"      = gmail_api when a connected token with read access exists, else imap, else off.
        "provider": "auto",
        "gmail_refresh_token": "", "gmail_client_id": "", "gmail_client_secret": "",
        "imap_host": "imap.gmail.com", "imap_user": "", "imap_password": "",
        "wait_seconds": 120,            # how long to wait for the code to arrive
        "poll_seconds": 5,
        # only mails from these senders (substring match on the From header) count as OTP mail for Naukri login
        "naukri_senders": ["naukri.com", "naukri"],
    },
    "ai": {
        "enabled": True,
        "base_url": "https://integrate.api.nvidia.com/v1",
        "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "api_key": "",
        "temperature": 0.2,
        "top_p": 0.95,
        "max_tokens": 2048,
        "enable_thinking": False,   # True = slower, may be more accurate for hard questions
        "timeout": 120,
    },
    "profile": {
        "first_name": "", "last_name": "", "email": "", "phone": "",
        "current_city": "", "preferred_locations": [],
        "total_experience_years": 1,
        "skill_years": {},              # e.g. {"python": 1.5, "fastapi": 1}
        "skills": [],
        "current_ctc_lpa": 0,           # in lakhs per annum, e.g. 3.6
        "expected_ctc_lpa": 0,
        "notice_period_days": 30,
        "current_company": "", "current_role": "",
        "education": "",
        "headline": "", "summary": "",
        "resume_path": "",
        "willing_to_relocate": "Yes",
        "comfortable_with_office": "Yes",
        "work_authorization": "Yes",
        "extra_facts": "",              # free text the AI may use when answering
    },
    "search": {
        "keywords": ["Python Developer"],
        "locations": ["India"],
        "experience": 1,                # Naukri's "experience" filter (years)
        "job_age_days": 7,              # 1, 3, 7, 15, 30 or 0 for any
        "work_mode": [],                # any of: "remote", "hybrid", "office"
        "max_pages_per_search": 3,
        "max_required_min_experience": 3,   # skip jobs asking for more than this many years minimum
        "skip_title_words": ["intern", "trainee", "sales", "telecaller", "manager", "director", "lead", ".net", "php"],
        "skip_company_words": [],
        "skip_description_words": [],
        "require_title_any": [],        # if non-empty, title must contain one of these
        "randomize_order": True,
    },
    "run": {
        "dry_run": False,               # True = go through everything but never press Apply
        # True = no visible browser window (the same Chrome profile + saved login is used).
        # Headless cannot do a first manual login: run once with --login (visible window), or give a
        # username/password (and mail access for OTP) so the bot can log in by itself.
        "headless": False,
        "max_applies_per_run": 20,
        "max_applies_per_day": 40,
        "run_non_stop": False,
        "repeat_wait_minutes": [45, 90],
        "delay_between_actions": [1.2, 3.5],     # seconds, random range
        "delay_between_jobs": [8, 25],           # seconds, random range
        "break_every_n_jobs": [5, 9],            # take a longer break after this many jobs (random)
        "break_seconds": [60, 170],
        "profile_dir": "",              # "" = <data dir>/chrome-profile
        "use_undetected_chromedriver": True,
        "chrome_version_main": None,    # e.g. 147 to pin the driver, None = auto
        "login_wait_seconds": 300,
        "max_chat_steps": 25,
        "skip_external_apply": True,
        "stop_on_unanswered_question": False,   # False = apply what you can, log the rest
    },
    # "Apply on company site": follow the button to the company's own career page and apply there.
    # The page is downloaded (healing/external/<domain>/index.html), NVIDIA reads it and says what to do next,
    # and what worked is remembered per domain in healing/domains.db (replayed next time without the AI).
    "external": {
        "enabled": True,
        "max_steps": 14,                # pages/forms to go through on one company site
        "max_seconds": 300,             # time limit per company site
        "max_ai_calls_per_site": 10,
        "max_heal_per_step": 3,         # AI re-tries on the same page after an error
        "max_items": 140,               # interactive elements described to the AI per page
        "html_chars": 30000,
        "plan_tokens": 2500,
        "db_path": "healing/domains.db",
        "save_html_dir": "healing/external",
        # Many company sites force you to register. OFF = such jobs are only logged (link saved).
        # ON  = the AI may register with your profile email + account_password (use a NEW password,
        #       not your Naukri one - it is typed into third-party sites).
        "create_accounts": False,
        "account_password": "",
        # sites that need their own login / are not company career sites: link is saved, nothing is tried
        "skip_domains": ["linkedin.com", "facebook.com", "instagram.com", "twitter.com", "x.com", "indeed.com",
                         "glassdoor.com", "whatsapp.com", "t.me"],
    },
    "healing": {
        "enabled": True,
        "dir": "healing",               # failed pages are saved as .html (+ .png) in healing/html
        "max_heals_per_run": 20,
        "max_attempts_per_element": 2,
        "max_html_chars": 45000,
        "max_unstick_steps": 6,
    },
}


def _merge(base: dict, over: dict) -> dict:
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def data_dir(profile: str = "default") -> str:
    """Working directory of one person. `profile` is a name or a mail-send uid (made filename-safe)."""
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in (profile or "default"))[:80] or "default"
    return os.path.join(DATA_HOME, safe)


def web_data_dir(uid: str, username: str) -> str:
    """Web sessions are isolated by authenticated user AND Naukri account."""
    import hashlib
    key = hashlib.sha256((uid + "\0" + username.strip().lower()).encode()).hexdigest()
    return data_dir("web-" + key)


def load(path: str = USER_CONFIG_PATH, profile: str = "default") -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(path, "r", encoding="utf-8") as f:
            _merge(cfg, json.load(f))
    except FileNotFoundError:
        pass
    apply_env(cfg)
    cfg["root"] = data_dir(profile)
    cfg["profile_name"] = profile
    return cfg


def apply_env(cfg: dict) -> dict:
    env = os.environ
    if env.get("NVIDIA_API_KEY"):        cfg["ai"]["api_key"] = env["NVIDIA_API_KEY"]
    if env.get("NAUKRI_USERNAME"):       cfg["account"]["username"] = env["NAUKRI_USERNAME"]
    if env.get("NAUKRI_PASSWORD"):       cfg["account"]["password"] = env["NAUKRI_PASSWORD"]
    if env.get("NAUKRI_IMAP_PASSWORD"):  cfg["mail"]["imap_password"] = env["NAUKRI_IMAP_PASSWORD"]
    # keys pasted from chat/docs often carry stray whitespace
    cfg["ai"]["api_key"] = (cfg["ai"].get("api_key") or "").strip()
    return cfg


def path(cfg: dict, *parts: str) -> str:
    return os.path.join(cfg["root"], *parts)
