"""Single-instance, authenticated web launcher. No raw browser logs or secrets are exposed."""
import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import HTTPException

import db
from naukri_bot.bridge import merged_naukri

_LOCK = threading.RLock()
_RUNS = {}
_ROOT = Path(__file__).resolve().parent
_TIMEOUT = 1800


def available():
    return (os.getenv("NAUKRI_WEB_RUN_ENABLED", "").lower() == "true"
            and os.name == "posix"
            and bool(shutil.which(os.getenv("CHROME_BIN", "chromium")))
            and bool(shutil.which(os.getenv("CHROMEDRIVER_PATH", "chromedriver"))))


def status(uid):
    with _LOCK:
        rec = _RUNS.get(uid, {})
        enabled = available()
        return {"available": enabled, "running": rec.get("running", False),
                "stopping": rec.get("stopping", False), "state": rec.get("state", "Idle" if enabled else "Unavailable"),
                "message": rec.get("message", "Ready. Save your Naukri settings before starting."
                                   if enabled else "Server browser unavailable. Deploy the Docker configuration to enable website runs.")}


def _kill(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


def _watch(uid, rec):
    proc = rec["proc"]
    timed_out = False
    try:
        code = proc.wait(timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill(proc, signal.SIGKILL)
        code = proc.wait()
    finally:
        # Also clean up any browser subprocesses left behind.
        _kill(proc, signal.SIGKILL)
    with _LOCK:
        if rec.get("stopping"):
            state, msg = "Stopped", "Run stopped. Applications already submitted cannot be undone."
        elif timed_out:
            state, msg = "Timed out", "Run reached the 30-minute server limit."
        elif code == 0:
            state, msg = "Completed", "Run completed."
            try:
                summary = (db.get_user(uid).get("naukri_status") or {}).get("last_summary")
                if summary:
                    msg += " " + str(summary)[:300]
            except Exception:
                pass
        elif code == 2:
            state, msg = "Login needed", "Check saved credentials. If Naukri requests manual verification, complete it separately; do not bypass it."
        else:
            state, msg = "Failed", "Browser run failed. Check server logs and saved settings."
        rec.update(running=False, stopping=False, state=state, message=msg)
        rec.pop("proc", None)


def start(uid, dry_run):
    with _LOCK:
        if not available():
            raise HTTPException(503, "Server browser unavailable. Deploy the Docker configuration first.")
        if any(r.get("running") for r in _RUNS.values()):
            raise HTTPException(409, "A Naukri browser run is already active. Try after it finishes.")
        user, sec = db.get_user(uid), db.get_secrets(uid)
        cfg = merged_naukri(user)
        if not sec.get("naukri_username") or not sec.get("naukri_password"):
            raise HTTPException(400, "Save your Naukri username and password first.")
        if not cfg["keywords"]:
            raise HTTPException(400, "Save at least one job keyword first.")
        dry_run = dry_run or bool(cfg["dry_run"])
        # Reserve a conservative application allowance in Firestore before launching.
        # This survives ephemeral disk loss; an interrupted run consumes its reserved slots.
        from datetime import datetime
        from zoneinfo import ZoneInfo
        day = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
        prev = user.get("naukri_web_budget") or {}
        used = int(prev.get("reserved", 0)) if prev.get("day") == day else 0
        limit = min(int(cfg["max_per_run"]), int(cfg["max_per_day"]) - used)
        if not dry_run and limit <= 0:
            raise HTTPException(400, "Today's website application allowance is exhausted.")
        args = [sys.executable, "-m", "naukri_bot.run", "--uid", uid, "--web-run", "--headless"]
        if dry_run:
            args.append("--dry-run")
        else:
            args += ["--max", str(limit)]
            db.update_user(uid, {"naukri_web_budget": {"day": day, "reserved": used + limit}})
        env = dict(os.environ)
        for key in ("NAUKRI_USERNAME", "NAUKRI_PASSWORD", "NAUKRI_IMAP_PASSWORD"):
            env.pop(key, None)
        try:
            proc = subprocess.Popen(args, cwd=_ROOT, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            if not dry_run:
                db.update_user(uid, {"naukri_web_budget": {"day": day, "reserved": used}})
            raise HTTPException(503, "Could not start the browser worker.")
        rec = {"proc": proc, "running": True, "stopping": False, "state": "Running",
               "message": "Dry run started; no applications will be submitted." if dry_run else "Application run started."}
        _RUNS[uid] = rec
        threading.Thread(target=_watch, args=(uid, rec), daemon=True).start()
        return status(uid)


def stop(uid):
    with _LOCK:
        rec = _RUNS.get(uid)
        if rec and rec.get("running") and not rec.get("stopping"):
            rec.update(stopping=True, state="Stopping", message="Stopping the browser run…")
            _kill(rec["proc"], signal.SIGKILL)
        return status(uid)
