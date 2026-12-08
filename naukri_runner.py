"""Single-instance, authenticated web launcher. No raw browser logs or secrets are exposed."""
import os
import json
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import HTTPException

import db
from naukri_bot.bridge import merged_naukri
from naukri_bot.settings import web_data_dir

_LOCK = threading.RLock()
_RUNS = {}
_ROOT = Path(__file__).resolve().parent
_TIMEOUT = 1800
_STAGES = {
    "Preparing": "Loading account and job settings.",
    "Starting browser": "Launching Chromium on the server.",
    "Checking login": "Checking the Naukri login session.",
    "Searching": "Searching and processing matching jobs.",
    "Finished": "Browser run finished.",
}
_ERRORS = {
    "sandbox": "Chromium sandbox initialization failed. The host must support the browser sandbox.",
    "memory": "The browser could not allocate memory. Check Render memory metrics.",
    "driver_version": "Chromium and ChromeDriver versions do not match.",
    "driver_missing": "Chromium or ChromeDriver could not be located.",
    "browser_start": "Chromium exited during startup. Check Render memory and browser compatibility.",
    "timeout": "A browser operation timed out.",
    "network": "A network or browser connection failed.",
    "dependency": "A Python dependency could not be imported.",
    "unexpected": "The worker encountered an unexpected error.",
}


def _read_events(rec):
    try:
        for raw in rec["proc"].stdout:
            if not raw.startswith(b"NAUKRI_EVENT ") or len(raw) > 4096:
                continue
            try:
                event = json.loads(raw[len(b"NAUKRI_EVENT "):])
                stage = event.get("stage")
                with _LOCK:
                    if stage in _STAGES:
                        rec["stage"] = stage
                        rec["events"].append(_STAGES[stage])
                        if stage == "Searching":
                            rec["processing"] = True
                    if stage == "Counts":
                        rec["counts"] = {k: max(0, min(100000, int(event.get(k, 0))))
                                         for k in ("applied", "skipped", "failed", "dry_run")}
                    if stage == "Error" and event.get("error") in _ERRORS:
                        if not rec.get("error") or rec["error"] in ("unexpected", "browser_start"):
                            rec["error"] = event["error"]
                    if stage == "Finished":
                        rec["finished"] = True
                    rec["events"] = rec["events"][-20:]
            except (ValueError, TypeError, AttributeError):
                continue
    finally:
        rec["proc"].stdout.close()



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
                "prompt_password": rec.get("prompt_password", False),
                "stage": rec.get("stage", ""), "events": rec.get("events", []), "counts": rec.get("counts", {}),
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
    rec["reader"].join(timeout=5)
    with _LOCK:
        # Release slots when no job processing began or a run completed.
        # Unknown/interrupted submissions remain reserved.
        if rec.get("reservation") and not rec["reader"].is_alive() and (not rec.get("processing") or rec.get("finished")):
            day, used, limit = rec["reservation"]
            actual = min(limit, rec.get("counts", {}).get("applied", 0))
            try:
                current = db.get_user(uid).get("naukri_web_budget") or {}
                if current.get("day") == day and current.get("reserved") == used + limit:
                    db.update_user(uid, {"naukri_web_budget": {"day": day, "reserved": used + actual}})
            except Exception:
                pass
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
        elif code == 3:
            rec["prompt_password"] = not rec["had_password"]
            state = "Login needed"
            msg = ("Your Naukri session needs login. Enter your password to continue."
                   if rec["prompt_password"] else
                   "Login failed. Check your password or any verification requested by Naukri, then try again.")
        elif code == 2:
            state, msg = "Login needed", "Session expired during the run. Some applications may already have been submitted. Start again to log in."
        else:
            state = "Failed"
            reason = _ERRORS.get(rec.get("error"))
            if code in (-9, 137):
                reason = "Worker was killed. Check Render memory metrics for a possible out-of-memory event."
            msg = f"{rec.get('stage', 'Preparing')}: {reason or 'Worker exited unexpectedly.'} (exit {code})"
        rec.update(running=False, stopping=False, state=state, message=msg)
        rec.pop("proc", None)


def start(uid, dry_run, password=None):
    with _LOCK:
        if not available():
            raise HTTPException(503, "Server browser unavailable. Deploy the Docker configuration first.")
        if any(r.get("running") for r in _RUNS.values()):
            raise HTTPException(409, "A Naukri browser run is already active. Try after it finishes.")
        user, sec = db.get_user(uid), db.get_secrets(uid)
        cfg = merged_naukri(user)
        username = sec.get("naukri_username", "")
        if not username:
            raise HTTPException(400, "Save your Naukri username first.")
        root = Path(web_data_dir(uid, username))
        if not cfg["keywords"]:
            raise HTTPException(400, "Save at least one job keyword first.")
        if not password and not (root / "session.json").is_file():
            raise HTTPException(428, "Naukri login required. Enter your password for this run.")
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
        proc = None
        try:
            proc = subprocess.Popen(args, cwd=_ROOT, env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            # Private pipe, never command-line arguments, environment variables or database.
            with proc.stdin:
                proc.stdin.write((json.dumps({"password": password or ""}) + "\n").encode("utf-8"))
        except OSError:
            if proc is not None:
                _kill(proc, signal.SIGKILL)
                proc.wait()
            if not dry_run:
                db.update_user(uid, {"naukri_web_budget": {"day": day, "reserved": used}})
            raise HTTPException(503, "Could not start the browser worker.")
        rec = {"proc": proc, "running": True, "stopping": False, "state": "Running",
               "had_password": bool(password), "reservation": None if dry_run else (day, used, limit),
               "stage": "Preparing", "events": [], "counts": {},
               "message": "Dry run started; no applications will be submitted." if dry_run else "Application run started."}
        _RUNS[uid] = rec
        rec["reader"] = threading.Thread(target=_read_events, args=(rec,), daemon=True)
        rec["reader"].start()
        threading.Thread(target=_watch, args=(uid, rec), daemon=True).start()
        return status(uid)


def stop(uid):
    with _LOCK:
        rec = _RUNS.get(uid)
        if rec and rec.get("running") and not rec.get("stopping"):
            rec.update(stopping=True, state="Stopping", message="Stopping the browser run…")
            _kill(rec["proc"], signal.SIGKILL)
        return status(uid)
