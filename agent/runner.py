"""Runs one job: start the browser worker, stream its progress to the website, obey Stop, report the outcome."""
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

from naukri_bot import web_progress

from agent import store
from agent.client import Conflict, NetworkError, Unauthorized

EXIT_LOGIN_NEEDED = (2, 3)


class Reporter:
    """Collects what the worker says, between two uploads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.logs: list[dict] = []
        self.stage = ""
        self.counts: dict | None = None
        self.login_error = ""
        self.error = ""
        self.summary = ""
        self.session = ""
        self.finished = False
        self.dirty = False

    def feed(self, event: dict) -> None:
        d = web_progress.describe(event)
        if not d:
            return
        with self.lock:
            for kind, msg in d.get("logs", []):
                self.logs.append({"kind": kind, "msg": msg})
            self.logs = self.logs[-400:]
            if "stage" in d:
                self.stage = d["stage"]
            if "counts" in d:
                self.counts = d["counts"]
            if "login_error" in d:
                self.login_error = d["login_error"]
            if "error" in d and not self.error:
                self.error = d["error"]
            self.summary = d.get("summary", self.summary)
            self.session = d.get("session", self.session)
            self.finished = self.finished or d.get("finished", False)
            self.dirty = True

    def take(self) -> dict:
        with self.lock:
            out = {"logs": self.logs[:100], "stage": self.stage, "counts": self.counts, "login_error": self.login_error}
            self.logs = self.logs[100:]
            self.dirty = bool(self.logs)
            return out

    def put_back(self, logs: list) -> None:
        with self.lock:
            self.logs = (logs + self.logs)[-400:]
            self.dirty = True


def worker_command(cfg_path: str) -> tuple[list, str | None]:
    """(argv, cwd) that start this program again as the browser worker."""
    if store.frozen():
        return [sys.executable, "--worker", cfg_path], None
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, "-m", "agent", "--worker", cfg_path], root


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill the worker and the Chrome / driver processes it started."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=20)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name or "resume.pdf")[:80] or "resume.pdf"


def prepare_resume(client, run: dict, root: str, cfg: dict, echo) -> None:
    meta = run.get("resume")
    if not meta:
        return
    dest = os.path.join(root, "resume", _safe(meta.get("name", "")))
    marker = dest + ".stamp"
    try:
        if os.path.exists(dest) and os.path.exists(marker) and open(marker).read() == meta.get("stamp", ""):
            cfg["profile"]["resume_path"] = dest
            return
        data = client.resume()
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        with open(marker, "w") as f:
            f.write(meta.get("stamp", ""))
        cfg["profile"]["resume_path"] = dest
    except (NetworkError, Conflict, Unauthorized, OSError) as exc:
        echo(f"Could not fetch your resume ({type(exc).__name__}); resume upload steps will be skipped.")


def _outcome(code: int, rep: Reporter, stopped: bool, timed_out: bool) -> tuple[str, str]:
    if stopped:
        return "stopped", "Run stopped. Applications already submitted cannot be undone."
    if timed_out:
        return "timeout", "The run reached the agent's time limit and was stopped."
    if code == 0:
        text = "Run completed."
        if rep.summary:
            text += " " + rep.summary
        return "completed", text
    if code in EXIT_LOGIN_NEEDED:
        if rep.login_error in ("access_denied", "challenge"):
            return "blocked", web_progress.LOGIN_ERRORS[rep.login_error]
        return "login_needed", ("Naukri login is needed. Start the run again and log in to Naukri in the Chrome window "
                                "on your PC (only once).")
    reason = web_progress.ERRORS.get(rep.error) or rep.summary or "The browser worker exited unexpectedly."
    return "failed", f"{reason} (exit {code})"


def run_job(client, run: dict, home: str, echo=print, command=None, flush_every: float = 3.0,
            heartbeat_every: float = 15.0, max_seconds: float = 3600) -> str:
    """Runs the job to its end. Returns the outcome that was reported to the website."""
    cfg = run["config"]
    root = os.path.join(home, "naukri", run.get("workspace") or "default")
    os.makedirs(root, exist_ok=True)
    cfg["root"] = root
    prepare_resume(client, run, root, cfg, echo)
    cfg_path = os.path.join(root, f".run-{run['id'][:8]}.json")
    fd = os.open(cfg_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    argv, cwd = (command or worker_command)(cfg_path)
    env = dict(os.environ, JM_SERVER=client.server, JM_TOKEN=client.h["Authorization"].split(" ", 1)[1],
               JM_RUN_ID=run["id"], PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {"start_new_session": True}
    rep = Reporter()
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                **kwargs)
    except OSError as exc:
        try:
            os.remove(cfg_path)
        except OSError:
            pass
        echo(f"Could not start the browser worker: {exc}")
        return _finish(client, run, "failed", "The agent could not start its browser worker.", rep, echo)

    def read():
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if line.startswith("NAUKRI_EVENT ") and len(line) <= 4096:
                try:
                    rep.feed(json.loads(line[len("NAUKRI_EVENT "):]))
                except ValueError:
                    pass
            elif line:
                echo("  " + line)
        proc.stdout.close()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    started = last_flush = last_sent = time.time()
    stopped = timed_out = False
    try:
        while proc.poll() is None or reader.is_alive():
            time.sleep(0.4)
            now = time.time()
            if now - last_flush >= flush_every:
                last_flush = now
                if rep.dirty or now - last_sent >= heartbeat_every:
                    stop = _push(client, run, rep, echo)
                    last_sent = now
                    if stop and not stopped and proc.poll() is None:
                        echo("Stop requested from the website. Closing Chrome...")
                        stopped = True
                        kill_tree(proc)
            if now - started > max_seconds and not timed_out and proc.poll() is None:
                echo("Time limit reached. Closing Chrome...")
                timed_out = True
                kill_tree(proc)
    except KeyboardInterrupt:
        stopped = True
        kill_tree(proc)
        reader.join(timeout=5)
        _finish(client, run, "stopped", "The agent was closed on your PC during the run.", rep, echo)
        raise
    finally:
        if proc.poll() is None:
            kill_tree(proc)
        try:
            os.remove(cfg_path)
        except OSError:
            pass
    reader.join(timeout=5)
    code = proc.wait()
    # Stop that arrived with the very last upload still counts
    outcome, message = _outcome(code, rep, stopped, timed_out)
    return _finish(client, run, outcome, message, rep, echo)


def _push(client, run, rep: Reporter, echo) -> bool:
    """Upload what is new. Returns True when the website says stop."""
    payload = rep.take()
    try:
        resp = client.progress(run["id"], payload["logs"], payload["stage"], payload["counts"], payload["login_error"])
        return bool(resp.get("stop"))
    except Conflict:
        return True                   # the website no longer wants this run (cancelled / expired / replaced)
    except Unauthorized:
        echo("The website no longer accepts this agent's connection code.")
        return True
    except NetworkError:
        rep.put_back(payload["logs"])  # try again with the next upload; the run itself continues
        return False


def _finish(client, run, outcome: str, message: str, rep: Reporter, echo) -> str:
    _push(client, run, rep, echo)
    delay = 3.0
    for attempt in range(8):           # the free web service may need a minute to wake up
        try:
            client.finish(run["id"], outcome, message, rep.counts, rep.login_error, rep.summary, rep.session)
            break
        except (Conflict, Unauthorized):
            break
        except NetworkError:
            time.sleep(delay)
            delay = min(delay * 2, 30)
    else:
        echo("Could not report the result to the website (it will show the run as lost).")
    echo(f"Run ended: {outcome}. {message}")
    return outcome
