"""Linked mode: run the Naukri bot for a mail-send user.

Everything the person already saved in mail-send is reused, nothing is typed twice:
  * NVIDIA key + chat model   <- Settings -> API keys / AI models (or the server NVIDIA_API_KEY)
  * Gmail (OTP / verification) <- the Gmail account connected in mail-send (needs the optional READ permission)
  * name, e-mail, phone, resume <- Settings -> Your profile / resume
  * Naukri login + search options <- Settings -> Naukri (password stored encrypted like the other secrets)

This runs where Chrome is installed (your PC / a VPS), with the same .env as the web app (Firebase + ENCRYPTION_KEY).
The Render web service only stores the settings; it cannot run a browser on the free plan."""
import os
import re
import time

from naukri_bot import settings

NAUKRI_DEFAULTS = {
    "headless": False,
    "dry_run": False,
    "keywords": [],                 # empty -> the keywords of the LinkedIn side are NOT reused (different search style)
    "locations": ["India"],
    "experience": 1,
    "job_age_days": 7,
    "work_mode": [],
    "max_per_run": 20,
    "max_per_day": 40,
    "skip_title_words": [],
    "use_mail_otp": True,           # read verification codes from the connected Gmail
    "imap_host": "imap.gmail.com",
    "imap_user": "",
    "model": "",                    # "" = the NVIDIA chat model chosen in mail-send settings
    "profile": {
        "total_experience_years": 0, "current_ctc_lpa": 0, "expected_ctc_lpa": 0, "notice_period_days": 30,
        "current_city": "", "current_company": "", "current_role": "", "education": "",
        "skills": [], "willing_to_relocate": "Yes", "extra_facts": "",
    },
}


def merged_naukri(user: dict) -> dict:
    out = dict(NAUKRI_DEFAULTS)
    out["profile"] = dict(NAUKRI_DEFAULTS["profile"])
    saved = user.get("naukri") or {}
    for k, v in saved.items():
        if k == "profile" and isinstance(v, dict):
            out["profile"].update(v)
        else:
            out[k] = v
    return out


def find_uid(db, who: str) -> str:
    """`who` is a Firebase uid or the e-mail the person signs in with."""
    if "@" not in who:
        return who
    docs = list(db.fs().collection("users").where("email", "==", who.strip().lower()).limit(1).stream())
    if not docs:
        docs = list(db.fs().collection("users").where("email", "==", who.strip()).limit(1).stream())
    if not docs:
        raise SystemExit(f"No mail-send user with e-mail {who}. Sign in to the web app once first.")
    return docs[0].id


def build_cfg(uid: str, db=None, storage=None, gm=None, mail_config=None) -> dict:
    """The bot's cfg dict for one mail-send user. The imports are injectable so tests need no network."""
    if db is None:
        import db  # noqa: F811
    if storage is None:
        import storage  # noqa: F811
    if gm is None:
        import gmail_service as gm  # noqa: F811
    if mail_config is None:
        import config as mail_config  # noqa: F811
    user, sec = db.get_user(uid), db.get_secrets(uid)
    n = merged_naukri(user)
    cand = user.get("candidate") or {}
    cfg = settings.load(path="", profile=uid)
    name = (cand.get("name") or user.get("name") or "").strip().split(" ", 1)
    p = cfg["profile"]
    p.update(n["profile"])
    p.update({"first_name": name[0] if name else "", "last_name": name[1] if len(name) > 1 else "",
              "email": cand.get("email") or user.get("email", ""), "phone": cand.get("phone", ""),
              "preferred_locations": user["settings"].get("preferred_locations") or n["locations"],
              "summary": (user.get("profile_text") or "")[:1500]})
    cfg["ai"]["api_key"] = (sec.get("nvidia_key") or getattr(mail_config, "NVIDIA_API_KEY", "") or "").strip()
    cfg["ai"]["base_url"] = getattr(mail_config, "NVIDIA_BASE_URL", cfg["ai"]["base_url"])
    cfg["ai"]["model"] = n["model"] or user["settings"].get("nvidia_chat_model") or cfg["ai"]["model"]
    s, r = cfg["search"], cfg["run"]
    s["keywords"] = [k for k in n["keywords"] if str(k).strip()] or s["keywords"]
    s["locations"] = n["locations"] or s["locations"]
    s["experience"], s["job_age_days"], s["work_mode"] = n["experience"], n["job_age_days"], n["work_mode"]
    if n["skip_title_words"]:
        s["skip_title_words"] = n["skip_title_words"]
    r["headless"], r["dry_run"] = bool(n["headless"]), bool(n["dry_run"])
    r["max_applies_per_run"], r["max_applies_per_day"] = int(n["max_per_run"]), int(n["max_per_day"])
    acc = cfg["account"]
    acc["username"] = sec.get("naukri_username", "")
    acc["password"] = sec.get("naukri_password", "")
    acc["manual_login"] = not (acc["username"] and acc["password"])
    # mailbox for verification codes
    m = cfg["mail"]
    m["enabled"] = bool(n["use_mail_otp"])
    if sec.get("gmail_refresh_token") and sec.get("gmail_can_read"):
        client = gm.client_for(sec) or {}
        m.update(gmail_refresh_token=sec["gmail_refresh_token"], gmail_client_id=client.get("client_id", ""),
                 gmail_client_secret=client.get("client_secret", ""))
    if sec.get("naukri_imap_password") and n["imap_user"]:
        m.update(imap_host=n["imap_host"], imap_user=n["imap_user"], imap_password=sec["naukri_imap_password"])
    settings.apply_env(cfg)
    _fetch_resume(cfg, user, storage, mail_config)
    return cfg


def _fetch_resume(cfg: dict, user: dict, storage, mail_config) -> None:
    """Download the main resume from Supabase to the bot's data folder (skipped when it is already there)."""
    meta = user.get("resume")
    if not meta or not meta.get("path"):
        return
    ext = os.path.splitext(meta["path"])[1] or ".pdf"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", meta.get("name") or "resume" + ext)
    dest = os.path.join(cfg["root"], "resume", safe)
    stamp = f"{meta.get('updated_at', '')}|{meta.get('size', '')}"
    marker = dest + ".stamp"
    try:
        if os.path.exists(dest) and os.path.exists(marker) and open(marker).read() == stamp:
            cfg["profile"]["resume_path"] = dest
            return
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(storage.download(mail_config.RESUME_BUCKET, meta["path"]))
        with open(marker, "w") as f:
            f.write(stamp)
        cfg["profile"]["resume_path"] = dest
    except Exception as exc:  # noqa: BLE001
        from naukri_bot.util import logger
        logger.info("Could not download your resume (%s) - resume upload steps will be skipped.", str(exc)[:100])


def report(db, uid: str, **fields) -> None:
    """Small status line shown in Settings -> Naukri. Never raises (the run is what matters)."""
    try:
        old = (db.get_user(uid).get("naukri_status") or {})
        db.update_user(uid, {"naukri_status": {**old, **fields, "updated_at": db.now_iso()}})
    except Exception:  # noqa: BLE001
        pass
