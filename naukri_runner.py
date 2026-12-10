"""Run coordinator for Naukri auto-apply.

The web service (Render) never opens a browser. It only keeps a small queue:

    website  --Start/Stop-->  this module  <--poll / progress / finish--  JobMailer Agent on the person's PC
                                  |
                           Firestore: users/<uid>/private/naukri_run   (the run: state, logs, counts)
                                      users/<uid>/private/naukri_agent (the paired PC: token hash, last seen)

* One run per user at a time. A run goes  queued -> running (-> stopping) -> done.
* The agent is the only thing that runs Chrome. It claims a queued run by polling, streams progress while it works
  and reports the outcome. A queued run nobody claims within QUEUE_TTL seconds expires, so Start never "fires later,
  by surprise" when a PC is switched on hours afterwards.
* State is kept in memory (one server process, as render.yaml configures) and written through to Firestore, so a
  restart or redeploy does not lose a running job. Progress is written at most every WRITE_EVERY seconds and agent
  presence at most every PRESENCE_EVERY seconds, which keeps an agent that polls every few seconds far inside
  Firestore's free quota.
"""
import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException

import db
from naukri_bot.bridge import merged_naukri

_LOCK = threading.RLock()
_RUNS: dict[str, dict] = {}          # uid -> run record (write-through cache)
_SAVED: dict[str, float] = {}        # uid -> when the run record was last written to Firestore
_AGENTS: dict[str, dict] = {}        # uid -> paired-PC record (cache): token_hash, host, version, last_seen
_PRESENCE_SAVED: dict[str, float] = {}
_MAINTENANCE_CHECK: dict[str, float] = {}

ONLINE_WINDOW = 30           # seconds without a poll before the PC counts as offline
QUEUE_TTL = 300              # a queued run nobody claimed expires after this many seconds
HEARTBEAT_TTL = 120          # a running run with no progress for this long is declared lost
WRITE_EVERY = 10             # seconds between Firestore writes of progress
PRESENCE_EVERY = 120         # seconds between Firestore writes of "last seen"
LOG_LIMIT = 400
TOKEN_PREFIX = "jma1"

KINDS = {"head", "success", "warn", "fail", "muted"}
OUTCOMES = {"completed", "failed", "login_needed", "blocked", "stopped", "timeout"}
ACTIVE = ("queued", "running", "stopping")
IDLE_MESSAGE = "Ready. Save your Naukri settings, then press Start."


# ------------------------------------------------------------------------------------------- helpers
def _now() -> float:
    return time.time()


def _clean(text, size: int) -> str:
    return "".join(ch for ch in str(text or "") if ch.isprintable()).strip()[:size]


def _today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()


def _clock() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%H:%M:%S")


def _log(rec: dict, kind: str, msg: str) -> None:
    rec["log_seq"] = rec.get("log_seq", 0) + 1
    rec.setdefault("logs", []).append({"seq": rec["log_seq"], "t": _clock(),
                                       "kind": kind if kind in KINDS else "muted", "msg": _clean(msg, 300)})
    rec["logs"] = rec["logs"][-LOG_LIMIT:]


def _load(uid: str) -> dict | None:
    with _LOCK:
        if uid not in _RUNS:
            data = db.get_private(uid, "naukri_run")
            _RUNS[uid] = data if data.get("id") else {}      # {} = "no run yet", remembered so polling stays free
            _SAVED[uid] = _now()
        return _RUNS[uid] or None


def _save(uid: str, rec: dict, force: bool = False) -> None:
    with _LOCK:
        _RUNS[uid] = rec
        if force or _now() - _SAVED.get(uid, 0) >= WRITE_EVERY:
            try:
                db.set_private(uid, "naukri_run", rec)
                _SAVED[uid] = _now()
            except Exception:  # noqa: BLE001  (the run matters more than the status copy)
                pass


# ----------------------------------------------------------------------------------- pairing / auth
def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _unb64(text: str) -> str:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()


def _agent(uid: str, cache_empty: bool = True) -> dict:
    """The paired-PC record of a user, read from Firestore once and then kept in memory."""
    with _LOCK:
        doc = _AGENTS.get(uid)
        if doc is None:
            doc = dict(db.get_private(uid, "naukri_agent"))
            if doc.get("token_hash") or cache_empty:
                _AGENTS[uid] = doc
        return doc


def _persist_agent(uid: str, doc: dict) -> None:
    try:
        db.set_private(uid, "naukri_agent", {k: v for k, v in doc.items() if not k.startswith("_")})
        _PRESENCE_SAVED[uid] = _now()
    except Exception:  # noqa: BLE001
        pass


def pair(uid: str, server_url: str) -> dict:
    """Create (or replace) the one agent token of this user. The token is shown once; only its hash is kept."""
    secret = secrets.token_urlsafe(32)
    token = f"{TOKEN_PREFIX}.{_b64(uid)}.{secret}"
    with _LOCK:
        doc = {"token_hash": _hash(secret), "created_at": db.now_iso()}
        _AGENTS[uid] = doc
        _persist_agent(uid, doc)
    code = "JM1." + _b64(json.dumps({"u": server_url.rstrip("/"), "t": token}, separators=(",", ":")))
    return {"code": code}


def revoke(uid: str) -> None:
    with _LOCK:
        _AGENTS[uid] = {}
        _persist_agent(uid, {})
        rec = _load(uid)
        if rec and rec.get("phase") in ACTIVE:
            _finish_locked(uid, rec, "failed", "The PC was disconnected from the website.")


def authenticate(token: str) -> str | None:
    """-> uid for a valid agent token, else None."""
    try:
        prefix, b, secret = (token or "").strip().split(".")
        if prefix != TOKEN_PREFIX or not secret:
            return None
        uid = _unb64(b)
    except (ValueError, UnicodeDecodeError):
        return None
    if not uid or len(uid) > 200:
        return None
    stored = _agent(uid, cache_empty=False).get("token_hash", "")
    if not stored or not hmac.compare_digest(stored, _hash(secret)):
        return None
    return uid


def _touch(uid: str, info: dict | None = None) -> None:
    now = _now()
    with _LOCK:
        doc = _agent(uid)
        changed = False
        for key in ("host", "version"):
            val = _clean((info or {}).get(key), 80)
            if val and val != doc.get(key):
                doc[key] = val
                changed = True
        doc["last_seen"] = now
        if doc.get("token_hash") and (changed or now - _PRESENCE_SAVED.get(uid, 0) >= PRESENCE_EVERY):
            _persist_agent(uid, doc)


def agent_view(uid: str) -> dict:
    with _LOCK:
        doc = _agent(uid)
        paired = bool(doc.get("token_hash"))
        last = float(doc.get("last_seen") or 0)
        return {"paired": paired, "online": bool(paired and last and _now() - last <= ONLINE_WINDOW),
                "host": doc.get("host", ""), "version": doc.get("version", ""),
                "last_seen_seconds": int(_now() - last) if last else None}


# --------------------------------------------------------------------------------------- lifecycle
def _finish_locked(uid: str, rec: dict, outcome: str, message: str, *, login_error: str = "", summary: str = "",
                   session: str = "", counts: dict | None = None) -> None:
    if counts:
        rec["counts"] = counts
    state = {"completed": "Completed", "failed": "Failed", "stopped": "Stopped", "timeout": "Timed out",
             "login_needed": "Login needed", "blocked": "Access blocked"}.get(outcome, "Failed")
    if outcome == "blocked" and login_error == "challenge":
        state = "Verification required"
    if rec.get("stop_requested") and outcome in ("failed", "stopped"):
        state, outcome = "Stopped", "stopped"
        if rec.get("started_at"):
            message = "Run stopped. Applications already submitted cannot be undone."
    rec.update(phase="done", outcome=outcome, state=state, message=_clean(message, 400), finished_at=_now(),
               login_error=login_error or rec.get("login_error", ""))
    _log(rec, {"completed": "success", "stopped": "warn"}.get(outcome, "fail" if outcome == "failed" else "warn"),
         f"{state}: {rec['message']}")
    applied = int((rec.get("counts") or {}).get("applied", 0))
    if applied and not rec.get("dry_run"):
        try:
            budget = db.get_user(uid).get("naukri_budget") or {}
            day = rec.get("day") or _today()
            used = int(budget.get("applied", 0)) if budget.get("day") == day else 0
            db.update_user(uid, {"naukri_budget": {"day": day, "applied": used + applied}})
        except Exception:  # noqa: BLE001
            pass
    try:
        from naukri_bot import bridge
        fields = {"last_run": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M")}
        if summary:
            fields["last_summary"] = summary
        if session:
            fields["session"] = session
        fields["last_error"] = rec["message"] if outcome in ("failed", "login_needed", "blocked") else ""
        bridge.report(db, uid, **fields)
    except Exception:  # noqa: BLE001
        pass
    _save(uid, rec, force=True)


def _expire(uid: str, rec: dict | None) -> None:
    """Apply the time limits lazily, whoever looks first (the UI poll or the agent poll)."""
    if not rec:
        return
    now = _now()
    if rec.get("phase") == "queued" and now - rec.get("created_at", now) > QUEUE_TTL:
        _finish_locked(uid, rec, "failed",
                       "Your PC agent did not pick this up within 5 minutes. Check that JobMailer Agent is running, then press Start again.")
        rec["state"] = "Expired"
        _save(uid, rec, force=True)
    elif rec.get("phase") in ("running", "stopping") and now - rec.get("heartbeat", now) > HEARTBEAT_TTL:
        rec["lost"] = True
        _finish_locked(uid, rec, "failed",
                       "Lost contact with your PC agent. It may be switched off or offline. Applications already submitted cannot be undone.")


def status(uid: str) -> dict:
    with _LOCK:
        rec = _load(uid) or {}
        _expire(uid, rec)
        agent = agent_view(uid)
        phase = rec.get("phase", "")
        running = phase in ACTIVE
        online = agent["online"]
        if running:
            state = {"queued": "Waiting for PC", "stopping": "Stopping"}.get(phase, "Running")
        else:
            state = rec.get("state") or ("Idle" if online else ("Offline" if agent["paired"] else "Not connected"))
        if rec and (running or rec.get("message")):
            message = rec.get("message", "")
        elif not agent["paired"]:
            message = "Connect your PC first (see “Your PC agent” above)."
        elif not online:
            message = "Your PC agent is offline. Start JobMailer Agent on your PC, then come back."
        else:
            message = IDLE_MESSAGE
        return {"available": online, "running": running, "stopping": phase == "stopping", "queued": phase == "queued",
                "state": state, "message": message, "stage": rec.get("stage", ""), "counts": rec.get("counts", {}),
                "run_id": rec.get("id", ""), "logs": list(rec.get("logs", [])), "login_error": rec.get("login_error", ""),
                "prompt_password": False, "events": [], "agent": agent}


def start(uid: str, dry_run: bool) -> dict:
    with _LOCK:
        rec = _load(uid)
        _expire(uid, rec)
        agent = agent_view(uid)
        if not agent["paired"]:
            raise HTTPException(409, "Connect your PC first (see “Your PC agent” above).")
        if not agent["online"]:
            raise HTTPException(503, "Your PC agent is offline. Start JobMailer Agent on your PC and try again.")
        if rec and rec.get("phase") in ACTIVE:
            raise HTTPException(409, "A Naukri run is already active.")
        user = db.get_user(uid)
        cfg = merged_naukri(user)
        if not cfg["keywords"]:
            raise HTTPException(400, "Save at least one job keyword first.")
        dry_run = bool(dry_run or cfg["dry_run"])
        day = _today()
        budget = user.get("naukri_budget") or {}
        used = int(budget.get("applied", 0)) if budget.get("day") == day else 0
        limit = min(int(cfg["max_per_run"]), int(cfg["max_per_day"]) - used)
        if not dry_run and limit <= 0:
            raise HTTPException(400, "Today's application allowance is used up. It resets at midnight (India time).")
        rec = {"id": uuid.uuid4().hex, "phase": "queued", "state": "Waiting for PC", "dry_run": dry_run,
               "limit": max(limit, 0), "day": day, "created_at": _now(), "heartbeat": _now(), "stop_requested": False,
               "stage": "", "counts": {}, "logs": [], "log_seq": 0, "login_error": "",
               "message": ("Dry run queued; no applications will be submitted. Waiting for your PC…" if dry_run
                           else "Run queued. Waiting for your PC to pick it up…")}
        _log(rec, "head", "Dry run requested; no applications will be submitted." if dry_run else "Application run requested.")
        _save(uid, rec, force=True)
        return status(uid)


def stop(uid: str) -> dict:
    with _LOCK:
        rec = _load(uid)
        if rec and rec.get("phase") == "queued":
            rec["stop_requested"] = True
            _log(rec, "warn", "Cancelled before it started.")
            _finish_locked(uid, rec, "stopped", "Run cancelled before it started.")
        elif rec and rec.get("phase") == "running":
            rec.update(phase="stopping", stop_requested=True, message="Stopping Chrome on your PC…")
            _log(rec, "warn", "Stop requested.")
            _save(uid, rec, force=True)
        return status(uid)


# ----------------------------------------------------------------------------------- agent side
def _queue_maintenance(uid: str, info: dict) -> dict | None:
    """Check opt-in settings infrequently; persist attempted slots before starting a browser."""
    import re
    from naukri_bot.maintenance_schedule import due_tasks
    version = str(info.get("version") or "")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or tuple(map(int, version.split("."))) < (1, 1, 0):
        return None
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    if now.hour < 9 or _now() < _MAINTENANCE_CHECK.get(uid, 0):
        return None
    _MAINTENANCE_CHECK[uid] = _now() + 60
    try:
        user = db.get_user(uid)
        cfg = merged_naukri(user)
        if not (cfg.get("refresh_resume_daily") or cfg.get("resave_preferences_twice_daily")) or cfg.get("dry_run"):
            return None
        state = db.get_private(uid, "naukri_maintenance") or {}
        tasks = due_tasks(now, cfg, state, bool((user.get("resume") or {}).get("path")))
        if not tasks:
            return None
        # Separate actions into independent runs so a failed upload does not consume a preference slot.
        first = next(iter(tasks))
        tasks = {first: tasks[first]}
        # Persist the attempt, not a claim of success. A crash or security check never causes a repeat.
        db.set_private(uid, "naukri_maintenance", {**state, **tasks})
    except Exception:
        return None
    rec = {"id": uuid.uuid4().hex, "phase": "queued", "state": "Waiting for PC", "dry_run": False,
           "maintenance": tasks, "limit": 0, "day": _today(), "created_at": _now(), "heartbeat": _now(),
           "stop_requested": False, "stage": "", "counts": {}, "logs": [], "log_seq": 0, "login_error": "",
           "message": "Scheduled Naukri profile maintenance queued (no job applications)."}
    _log(rec, "head", rec["message"])
    _save(uid, rec, force=True)
    return rec


def agent_poll(uid: str, info: dict, busy: bool) -> dict:
    """Called every few seconds by the agent. Returns {"run": None} or the run to start, with its bot config."""
    with _LOCK:
        _touch(uid, info)
        rec = _load(uid)
        _expire(uid, rec)
        if rec and rec.get("phase") in ("running", "stopping") and not busy:
            # the agent restarted (or crashed) while it held this run: nothing is running any more
            _finish_locked(uid, rec, "failed", "The PC agent restarted during the run. Applications already submitted cannot be undone.")
        if not busy and (not rec or rec.get("phase") not in ACTIVE):
            rec = _queue_maintenance(uid, info) or rec
        if busy or not rec or rec.get("phase") != "queued":
            return {"run": None}
        from naukri_bot import bridge
        try:
            cfg = bridge.build_agent_cfg(uid, rec.get("limit", 0), rec.get("dry_run", False))
        except Exception as exc:  # noqa: BLE001
            _finish_locked(uid, rec, "failed", f"Could not prepare the run: {_clean(exc, 160)}")
            return {"run": None}
        user = db.get_user(uid)
        resume = user.get("resume") or None
        tasks = rec.get("maintenance") or {}
        if tasks:
            cfg["run"]["maintenance"] = tasks
        elif not rec.get("dry_run"):
            # A normal apply run takes precedence over idle scheduling, but must perform due
            # opted-in maintenance in the same Chrome session before searching for jobs.
            from naukri_bot.maintenance_schedule import due_tasks, supports_preflight
            preferences = merged_naukri(user)
            if preferences.get("refresh_resume_daily") or preferences.get("resave_preferences_twice_daily"):
                if not supports_preflight(info.get("version")):
                    _finish_locked(uid, rec, "failed", "Update the PC agent to version 1.2 or newer for maintenance before applying.")
                    return {"run": None}
                try:
                    state = db.get_private(uid, "naukri_maintenance") or {}
                    due = due_tasks(datetime.now(ZoneInfo("Asia/Kolkata")), preferences, state, bool(resume and resume.get("path")))
                except Exception:
                    _finish_locked(uid, rec, "failed", "Could not check profile maintenance. No applications were started.")
                    return {"run": None}
                if due:
                    rec["preflight_maintenance"] = due
                    cfg["run"]["preflight_maintenance"] = due
                    _log(rec, "head", "Pending profile maintenance will run before job search: " + ", ".join(due))
                else:
                    _log(rec, "muted", "No profile maintenance due in this time window (already attempted, not scheduled yet, or no saved resume).")
                if preferences.get("refresh_resume_daily") and not (resume and resume.get("path")):
                    _log(rec, "warn", "No resume saved on the website; upload one in Settings to enable the daily refresh.")
        rec.update(phase="running", state="Running", started_at=_now(), heartbeat=_now(),
                   message="Scheduled profile maintenance started on your PC." if tasks else "Dry run started on your PC; no applications will be submitted." if rec["dry_run"]
                   else "Application run started on your PC.")
        _log(rec, "head", "Your PC picked up the run.")
        _save(uid, rec, force=True)
        return {"run": {"id": rec["id"], "dry_run": rec["dry_run"], "limit": rec["limit"], "config": cfg,
                        "maintenance": tasks,
                        "workspace": _hash(uid)[:12],
                        "resume": ({"name": resume.get("name", "resume.pdf"), "stamp": f"{resume.get('updated_at', '')}|{resume.get('size', '')}"}
                                   if resume and resume.get("path") else None)}}


def _current(uid: str, run_id: str) -> dict:
    rec = _load(uid)
    if not rec or rec.get("id") != run_id:
        raise HTTPException(409, "That run is no longer current.")
    return rec


def agent_progress(uid: str, run_id: str, logs: list, stage: str, counts: dict | None, login_error: str) -> dict:
    with _LOCK:
        _touch(uid)
        rec = _current(uid, run_id)
        if rec.get("phase") == "done" and not rec.get("lost"):
            return {"stop": True}
        rec["heartbeat"] = _now()
        for item in logs[:100]:
            _log(rec, item.get("kind", "muted"), item.get("msg", ""))
            # Record only tasks the worker actually started, after login. If login failed or
            # the first task failed, a not-yet-started preflight task stays due.
            for task, text in (("resume", "Refreshing résumé from the saved frontend file."),
                               ("preferences", "Opening existing job preferences without changing values.")):
                slot = (rec.get("preflight_maintenance") or {}).get(task)
                if slot and item.get("msg") == text:
                    try:
                        state = db.get_private(uid, "naukri_maintenance") or {}
                        db.set_private(uid, "naukri_maintenance", {**state, task: slot})
                    except Exception:
                        pass
        if stage:
            rec["stage"] = _clean(stage, 40)
        if counts:
            rec["counts"] = {k: max(0, min(100000, int(counts.get(k, 0)))) for k in ("applied", "skipped", "failed", "dry_run")}
        if login_error:
            rec["login_error"] = _clean(login_error, 40)
        _save(uid, rec)
        return {"stop": bool(rec.get("stop_requested"))}


def agent_finish(uid: str, run_id: str, outcome: str, message: str, counts: dict | None, login_error: str,
                 summary: str, session: str) -> dict:
    with _LOCK:
        _touch(uid)
        rec = _current(uid, run_id)
        if rec.get("phase") == "done" and not rec.get("lost"):
            return {"ok": True}
        rec.pop("lost", None)
        if outcome not in OUTCOMES:
            outcome = "failed"
        clean_counts = None
        if counts:
            clean_counts = {k: max(0, min(100000, int(counts.get(k, 0)))) for k in ("applied", "skipped", "failed", "dry_run")}
        _finish_locked(uid, rec, outcome, message or {"completed": "Run completed."}.get(outcome, "Run ended."),
                       login_error=_clean(login_error, 40), summary=_clean(summary, 300),
                       session=session if session in ("saved", "needs_login") else "", counts=clean_counts)
        return {"ok": True}


def active_run_id(uid: str) -> str:
    """Id of the run this user's agent is working on right now ('' if none). Gates the mailbox lookups."""
    with _LOCK:
        rec = _load(uid)
        return rec["id"] if rec and rec.get("phase") in ("running", "stopping") else ""
