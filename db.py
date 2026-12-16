"""Firestore access. The browser NEVER talks to Firestore directly — only this
backend does (firebase-admin bypasses security rules, and firestore.rules
denies every client). That is what keeps each user's API keys private."""
import base64
import json
import uuid
from datetime import datetime, timezone

import firebase_admin
from firebase_admin import auth as fb_auth
from firebase_admin import credentials, firestore

import dashboard_cache
import config
import crypto

_client = None

# Cheap, per-user change tokens for the live dashboard. This service uses one
# Uvicorn process; a new process gets a new epoch so clients resync on restart.
_dashboard_epoch = uuid.uuid4().hex
_job_revisions: dict[str, str] = {}
_queue_revisions: dict[str, str] = {}


def dashboard_revisions(uid: str) -> dict[str, str]:
    return {"jobs_revision": _job_revisions.get(uid, _dashboard_epoch),
            "queue_revision": _queue_revisions.get(uid, _dashboard_epoch)}


def _touch_jobs(uid: str, ids=()) -> None:
    dashboard_cache.changed(uid, ids)
    _job_revisions[uid] = uuid.uuid4().hex


def _touch_queue(uid: str) -> None:
    _queue_revisions[uid] = uuid.uuid4().hex

USER_DEFAULTS = {
    "candidate": {"name": "", "email": "", "phone": "", "linkedin": "", "github": ""},
    "profile_text": "",
    "keywords": [],
    "resume": None,
    "resumes": [],                                    # extra resumes (the default one is "resume")
    "gmail": {"connected": False, "email": ""},
    "settings": {
        "min_score": 60,
        "strict_match": True,                         # only posts that match your search phrases
        "exclude_words": [],                          # e.g. ["intern", "unpaid"]
        "assistant_model": config.DEFAULT_ASSISTANT_MODEL,
        "max_age_days": 5,
        "require_contact": True,
        "preferred_locations": [],
        "strict_location": False,
        "include_remote": True,
        "max_send_per_run": 40,
        "timezone": config.DEFAULT_TZ,
        "vision_model": config.DEFAULT_VISION_MODEL,
        "chat_model": config.DEFAULT_CHAT_MODEL,
        "llm_provider": "auto",                       # auto | groq | nvidia
        "nvidia_vision_model": config.DEFAULT_NVIDIA_VISION_MODEL,
        "nvidia_chat_model": config.DEFAULT_NVIDIA_CHAT_MODEL,
        "nvidia_thinking": False,                     # Nemotron "enable_thinking" (slower, rarely needed here)
        "resume_model": config.RESUME_MODEL,
        "daily_cap": config.DEFAULT_DAILY_CAP,
        "warmup": True,
        "opt_out_line": False,
        "blocklist": [],                              # addresses / domains never to mail
        "telegram_chat_id": "",
        "email_summary": False,
        "retention_days": 0,                          # 0 = keep jobs forever
        "greenhouse_boards": [],
        "lever_companies": [],
        "adzuna_country": "in",
    },
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _service_account() -> dict:
    raw = config.FIREBASE_SERVICE_ACCOUNT_JSON
    if not raw:
        raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON is not set")
    if not raw.lstrip().startswith("{"):
        raw = base64.b64decode(raw).decode()
    return json.loads(raw)


def fs():
    global _client
    if _client is None:
        if not firebase_admin._apps:
            firebase_admin.initialize_app(credentials.Certificate(_service_account()))
        _client = firestore.client()
    return _client


def verify_token(token: str) -> dict:
    fs()  # make sure the app is initialised
    return fb_auth.verify_id_token(token)


# ---------------------------------------------------------------- users ----

def _deep_merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in (extra or {}).items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def get_user(uid: str) -> dict:
    snap = fs().collection("users").document(uid).get()
    return _deep_merge(USER_DEFAULTS, snap.to_dict() if snap.exists else {})


def ensure_user(uid: str, claims: dict) -> dict:
    ref = fs().collection("users").document(uid)
    snap = ref.get()
    if snap.exists:
        return _deep_merge(USER_DEFAULTS, snap.to_dict() or {})
    else:
        ref.set({
            "email": claims.get("email", ""),
            "name": claims.get("name", ""),
            "photo": claims.get("picture", ""),
            "created_at": now_iso(),
            "candidate": {"name": claims.get("name", ""), "email": claims.get("email", "")},
        })
    return get_user(uid)


def update_user(uid: str, fields: dict) -> None:
    fs().collection("users").document(uid).set(fields, merge=True)
    _touch_jobs(uid)


def clear_user_field(uid: str, field: str, value=None) -> None:
    fs().collection("users").document(uid).set({field: value}, merge=True)
    _touch_jobs(uid)


# -------------------------------------------------------------- secrets ----

def _secret_ref(uid: str):
    return fs().collection("users").document(uid).collection("private").document("secrets")


def get_secrets(uid: str) -> dict:
    snap = _secret_ref(uid).get()
    return crypto.decrypt_json((snap.to_dict() or {}).get("blob", "")) if snap.exists else {}


def save_secrets(uid: str, data: dict) -> None:
    _secret_ref(uid).set({"blob": crypto.encrypt_json(data), "updated_at": now_iso()})


# ----------------------------------------------------------------- jobs ----

def _jobs(uid: str):
    return fs().collection("users").document(uid).collection("jobs")


def list_jobs(uid: str, limit: int = 600) -> list[dict]:
    q = _jobs(uid).order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit)
    return [{**d.to_dict(), "id": d.id} for d in q.stream()]


def dashboard_jobs(uid: str) -> list[dict]:
    jobs = _jobs(uid)

    def page(after, size):
        query = jobs.order_by("created_at", direction=firestore.Query.DESCENDING)
        if after:
            query = query.order_by("__name__", direction=firestore.Query.DESCENDING)
            query = query.start_after({"created_at": after["created_at"],
                                       "__name__": jobs.document(after["id"])})
        return query.limit(size).stream()

    def fetch(ids):
        return fs().get_all([jobs.document(key) for key in ids])

    return dashboard_cache.read(uid, page, fetch)


def get_job(uid: str, job_id: str) -> dict | None:
    d = _jobs(uid).document(job_id).get()
    return {**d.to_dict(), "id": d.id} if d.exists else None


def add_job(uid: str, row: dict) -> str:
    ref = _jobs(uid).document()
    ref.set({**row, "created_at": now_iso()})
    _touch_jobs(uid, [ref.id])
    return ref.id


def add_jobs(uid: str, rows: list[dict]) -> list[str]:
    if len(rows) > 100:
        raise ValueError("Too many recipients in one post")
    batch = fs().batch()
    ids = []
    for row in rows:
        ref = _jobs(uid).document()
        batch.set(ref, {**row, "created_at": now_iso()})
        ids.append(ref.id)
    batch.commit()
    _touch_jobs(uid, ids)
    return ids


def split_job(uid: str, job_id: str, rows: list[dict]) -> list[str]:
    if not rows or len(rows) > 100:
        raise ValueError("Invalid recipient count")
    batch = fs().batch()
    ids = [job_id]
    batch.update(_jobs(uid).document(job_id), rows[0])
    for row in rows[1:]:
        ref = _jobs(uid).document()
        batch.set(ref, {**row, "created_at": now_iso()})
        ids.append(ref.id)
    batch.commit()
    _touch_jobs(uid, ids)
    return ids


def update_job(uid: str, job_id: str, fields: dict) -> None:
    _jobs(uid).document(job_id).update(fields)
    _touch_jobs(uid, [job_id])


def delete_job(uid: str, job_id: str) -> None:
    _jobs(uid).document(job_id).delete()
    _touch_jobs(uid, [job_id])


# ----------------------------------------------------------------- runs ----

def add_run(uid: str, data: dict) -> None:
    fs().collection("users").document(uid).collection("runs").add(data)


def list_runs(uid: str, limit: int = 15) -> list[dict]:
    q = (fs().collection("users").document(uid).collection("runs")
         .order_by("started_at", direction=firestore.Query.DESCENDING).limit(limit))
    return [{**d.to_dict(), "id": d.id} for d in q.stream()]


# ------------------------------------------------------------ schedules ----
# Top-level collection (not a sub-collection) so the cron tick can fetch every
# enabled schedule of every user with ONE simple query — no composite index.

def schedules():
    return fs().collection("schedules")


# ---------------------------------------------------------------- queue ----
# Posts fetched from HarvestAPI but not yet judged by the AI. They survive crashes,
# API errors, Stop and server restarts, and are checked first on the next run.

def _queue(uid: str):
    return fs().collection("users").document(uid).collection("queue")


def queue_add(uid: str, items: dict[str, dict]) -> None:
    pairs = list(items.items())
    for start in range(0, len(pairs), 400):          # Firestore batch limit is 500
        batch = fs().batch()
        for qid, data in pairs[start:start + 400]:
            batch.set(_queue(uid).document(qid), data)
        batch.commit()
        _touch_queue(uid)


def queue_list(uid: str) -> list[dict]:
    rows = [{**d.to_dict(), "id": d.id} for d in _queue(uid).stream()]
    rows.sort(key=lambda r: (r.get("attempts", 0), r.get("queued_at", "")))
    return rows


def queue_count(uid: str) -> int:
    return int(_queue(uid).count().get()[0][0].value)


def queue_update(uid: str, qid: str, fields: dict) -> None:
    _queue(uid).document(qid).update(fields)


def queue_remove(uid: str, qid: str) -> None:
    _queue(uid).document(qid).delete()
    _touch_queue(uid)


def queue_clear(uid: str) -> int:
    docs = list(_queue(uid).stream())
    for start in range(0, len(docs), 400):
        batch = fs().batch()
        for d in docs[start:start + 400]:
            batch.delete(d.reference)
        batch.commit()
        _touch_queue(uid)
    return len(docs)


def _seen_ref(uid: str):
    return fs().collection("users").document(uid).collection("private").document("seen")


def get_seen(uid: str) -> list[str]:
    snap = _seen_ref(uid).get()
    return list((snap.to_dict() or {}).get("ids", [])) if snap.exists else []


def save_seen(uid: str, ids: list[str]) -> None:
    _seen_ref(uid).set({"ids": ids[-config.SEEN_LIMIT:]})


# ---------------------------------------------------------------- audit ----

def add_audit(uid: str, data: dict) -> None:
    """What the chat assistant did after you approved it."""
    fs().collection("users").document(uid).collection("audit").add({**data, "at": now_iso()})


# ------------------------------------------------- small private records ----

def get_private(uid: str, name: str) -> dict:
    snap = fs().collection("users").document(uid).collection("private").document(name).get()
    return (snap.to_dict() or {}) if snap.exists else {}


def set_private(uid: str, name: str, data: dict) -> None:
    fs().collection("users").document(uid).collection("private").document(name).set(data)
    if name == "contacted":
        _touch_jobs(uid)


# --------------------------------------------------------- data privacy ----

def user_ids() -> list[str]:
    return [d.id for d in fs().collection("users").stream()]


def list_all_jobs(uid: str) -> list[dict]:
    return [{**d.to_dict(), "id": d.id} for d in _jobs(uid).stream()]


def list_audit(uid: str) -> list[dict]:
    return [d.to_dict() for d in fs().collection("users").document(uid).collection("audit").stream()]


def delete_all_user_data(uid: str) -> None:
    root = fs().collection("users").document(uid)
    for name in ("jobs", "runs", "queue", "audit", "private"):
        for d in list(root.collection(name).stream()):
            d.reference.delete()
    for d in list(schedules().where("uid", "==", uid).stream()):
        d.reference.delete()
    root.delete()
    dashboard_cache.forget(uid)
    _touch_jobs(uid)
    _touch_queue(uid)
