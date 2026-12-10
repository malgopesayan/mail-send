"""Settings API for the Naukri auto-applier (Settings -> Naukri).

The web service only STORES the settings and QUEUES runs (naukri_runner.py). The browser part (naukri_bot/) runs on
your own PC through the JobMailer Agent (agent/), see naukri_agent_api.py. Optional CLI on a machine with the .env:
    python -m naukri_bot.run --uid <your uid>            # or --email you@gmail.com
A saved Naukri password (older versions) is encrypted with the other secrets, never sent back to the browser and
never sent to the agent."""
from fastapi import APIRouter, Depends, HTTPException
from naukri_bot.contact import phone_digits
import naukri_runner
from pydantic import BaseModel, Field

import crypto
import db
from auth import current_user
from naukri_bot.bridge import NAUKRI_DEFAULTS, merged_naukri

router = APIRouter()


class NaukriProfileIn(BaseModel):
    phone: str | None = Field(None, max_length=40)
    total_experience_years: float | None = Field(None, ge=0, le=60)
    current_ctc_lpa: float | None = Field(None, ge=0, le=1000)
    expected_ctc_lpa: float | None = Field(None, ge=0, le=1000)
    notice_period_days: int | None = Field(None, ge=0, le=365)
    current_city: str | None = Field(None, max_length=80)
    current_company: str | None = Field(None, max_length=120)
    current_role: str | None = Field(None, max_length=120)
    education: str | None = Field(None, max_length=200)
    skills: list[str] | None = None
    extra_facts: str | None = Field(None, max_length=1500)


class NaukriIn(BaseModel):
    refresh_resume_daily: bool | None = None
    resave_preferences_twice_daily: bool | None = None
    headless: bool | None = None
    dry_run: bool | None = None
    keywords: list[str] | None = None
    locations: list[str] | None = None
    experience: int | None = Field(None, ge=0, le=30)
    job_age_days: int | None = Field(None, ge=0, le=30)
    work_mode: list[str] | None = None
    max_per_run: int | None = Field(None, ge=1, le=60)
    max_per_day: int | None = Field(None, ge=1, le=100)
    skip_title_words: list[str] | None = None
    use_mail_otp: bool | None = None
    imap_host: str | None = Field(None, max_length=120)
    imap_user: str | None = Field(None, max_length=200)
    profile: NaukriProfileIn | None = None
    # secrets: None = unchanged, "" = remove
    username: str | None = Field(None, max_length=200)
    password: str | None = Field(None, max_length=200)
    imap_password: str | None = Field(None, max_length=200)


def _clean_list(items, limit=20, size=80) -> list[str]:
    return [s.strip()[:size] for s in (items or []) if s and s.strip()][:limit]


def _view(uid: str) -> dict:
    user, sec = db.get_user(uid), db.get_secrets(uid)
    n = merged_naukri(user)
    n["profile"]["phone"] = n["profile"].get("phone") or (user.get("candidate") or {}).get("phone", "")
    return {
        "settings": n,
        "account": {"username": sec.get("naukri_username", ""), "password_saved": bool(sec.get("naukri_password")),
                    "imap_password_saved": bool(sec.get("naukri_imap_password")),
                    "imap_password": crypto.mask(sec.get("naukri_imap_password", "")) if sec.get("naukri_imap_password") else ""},
        "mail": {"gmail_connected": bool(sec.get("gmail_refresh_token")),
                 "gmail_can_read": bool(sec.get("gmail_refresh_token") and sec.get("gmail_can_read"))},
        "status": user.get("naukri_status") or {},
        "uid": uid,
    }


@router.get("/api/naukri")
def get_naukri(u: dict = Depends(current_user)):
    return _view(u["uid"])


@router.put("/api/naukri")
def save_naukri(body: NaukriIn, u: dict = Depends(current_user)):
    uid = u["uid"]
    user, cur = db.get_user(uid), None
    cur = dict(user.get("naukri") or {})
    for key in ("refresh_resume_daily", "resave_preferences_twice_daily", "headless", "dry_run", "experience", "job_age_days", "max_per_run", "max_per_day", "use_mail_otp",
                "imap_host", "imap_user"):
        v = getattr(body, key)
        if v is not None:
            cur[key] = v.strip() if isinstance(v, str) else v
    for key in ("keywords", "locations", "skip_title_words"):
        v = getattr(body, key)
        if v is not None:
            cur[key] = _clean_list(v)
    if body.work_mode is not None:
        cur["work_mode"] = [m for m in _clean_list(body.work_mode, 3) if m in ("remote", "hybrid", "office")]
    if body.profile is not None:
        prof = dict(cur.get("profile") or {})
        for key, v in body.profile.model_dump(exclude_none=True).items():
            if key == "phone" and v.strip() and not phone_digits(v):
                raise HTTPException(400, "Enter a valid mobile number (7–15 digits, optional country code).")
            prof[key] = _clean_list(v, 40, 60) if key == "skills" else (v.strip() if isinstance(v, str) else v)
        cur["profile"] = prof
    if int(cur.get("max_per_run", 20)) > int(cur.get("max_per_day", 40)):
        raise HTTPException(400, "Per-run limit cannot be higher than the per-day limit")
    db.update_user(uid, {"naukri": cur})
    if any(x is not None for x in (body.username, body.password, body.imap_password)):
        sec = db.get_secrets(uid)
        for field, key in (("username", "naukri_username"), ("password", "naukri_password"),
                           ("imap_password", "naukri_imap_password")):
            v = getattr(body, field)
            if v is None:
                continue
            v = v.strip()
            if v:
                sec[key] = v
            else:
                sec.pop(key, None)
        db.save_secrets(uid, sec)
    return _view(uid)


class NaukriRunIn(BaseModel):
    dry_run: bool = True


@router.get("/api/naukri/run")
def naukri_run_status(u: dict = Depends(current_user)):
    return naukri_runner.status(u["uid"])


@router.post("/api/naukri/run")
def start_naukri_run(body: NaukriRunIn, u: dict = Depends(current_user)):
    """Queue a run. The JobMailer Agent on the person's PC picks it up and does the browsing."""
    return naukri_runner.start(u["uid"], body.dry_run)


@router.post("/api/naukri/run/stop")
def stop_naukri_run(u: dict = Depends(current_user)):
    return naukri_runner.stop(u["uid"])
