"""PC-agent architecture: pairing, the run queue on the web side, and the agent's runner against the real API."""
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

import config
import db
import naukri_agent_api
import naukri_runner
from conftest import UID
from naukri_bot import web_progress
from agent import client as agent_client, store
from agent.remote_mail import RemoteMailbox
from agent.runner import run_job

FAKE = str(Path(__file__).parent / "fake_worker.py")


# ---------------------------------------------------------------------------------------------- helpers
def pair(env):
    r = env.client.post("/api/naukri/agent/pair")
    assert r.status_code == 200, r.text
    server, token = store.decode_code(r.json()["code"])
    return server, token, {"Authorization": f"Bearer {token}"}


def online(env, headers):
    r = env.client.post("/api/agent/hello", json={"host": "PC-1", "version": "1.0.0"}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def setup(env, keywords=("AI Engineer",), **naukri):
    env.client.put("/api/naukri", json={"keywords": list(keywords), **naukri})
    server, token, h = pair(env)
    online(env, h)
    return h


def poll(env, h, busy=False):
    return env.client.post("/api/agent/poll", json={"host": "PC-1", "version": "1.0.0", "busy": busy}, headers=h).json()


class Adapter:
    """Lets the real agent client talk to the in-process app."""
    def __init__(self, env):
        self.env = env

    def request(self, method, url, **kw):
        kw.pop("timeout", None)
        return self.env.client.request(method, url.replace("http://testserver", ""), **kw)


def agent_client_for(env, token):
    return agent_client.ServerClient("http://testserver", token, host="PC-1", session=Adapter(env))


def fake_cmd(cfg_path):
    return [sys.executable, FAKE, cfg_path], None


# ---------------------------------------------------------------------------------------------- pairing
def test_pairing_code_roundtrip_and_status(env):
    assert env.client.get("/api/naukri/agent").json() == {"paired": False, "online": False, "host": "", "version": "",
                                                          "last_seen_seconds": None}
    server, token, h = pair(env)
    assert server.startswith("http") and token.startswith("jma1.")
    st = env.client.get("/api/naukri/agent").json()
    assert st["paired"] is True and st["online"] is False
    me = online(env, h)
    assert me["ok"] and me["email"] == "me@example.com"
    st = env.client.get("/api/naukri/agent").json()
    assert st["online"] is True and st["host"] == "PC-1" and st["version"] == "1.0.0"


def test_only_the_hash_of_the_token_is_stored(env):
    _, token, _ = pair(env)
    secret = token.split(".")[2]
    raw = str(env.fs.store)
    assert secret not in raw and "token_hash" in raw


def test_bad_tokens_are_rejected(env):
    _, token, h = pair(env)
    prefix, b, secret = token.split(".")
    for bad in ("", "Bearer", "Bearer nonsense", f"Bearer {prefix}.{b}.wrong", f"Bearer {prefix}.{b}.",
                f"Bearer {prefix}.{b[:-2]}.{secret}", f"Bearer x.{b}.{secret}"):
        r = env.client.post("/api/agent/poll", json={}, headers={"Authorization": bad})
        assert r.status_code == 401, bad
    assert env.client.post("/api/agent/poll", json={}).status_code == 401


def test_new_code_replaces_old_and_disconnect_revokes(env):
    _, old, old_h = pair(env)
    _, new, new_h = pair(env)
    assert env.client.post("/api/agent/hello", json={}, headers=old_h).status_code == 401
    assert env.client.post("/api/agent/hello", json={}, headers=new_h).status_code == 200
    r = env.client.delete("/api/naukri/agent")
    assert r.json()["paired"] is False
    assert env.client.post("/api/agent/hello", json={}, headers=new_h).status_code == 401


def test_decode_code_errors():
    for bad in ("", "abc", "JM1.", "JM1.@@@"):
        with pytest.raises(ValueError):
            store.decode_code(bad)
    import base64
    plain = "JM1." + base64.urlsafe_b64encode(json.dumps({"u": "http://evil.example", "t": "x"}).encode()).decode()
    with pytest.raises(ValueError):
        store.decode_code(plain)                      # http to a remote host is refused


# ------------------------------------------------------------------------------------- starting a run
def test_start_needs_a_paired_online_pc_and_keywords(env):
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"]})
    r = env.client.post("/api/naukri/run", json={"dry_run": True})
    assert r.status_code == 409 and "Connect your PC" in r.text
    _, _, h = pair(env)
    r = env.client.post("/api/naukri/run", json={"dry_run": True})
    assert r.status_code == 503 and "offline" in r.text
    online(env, h)
    env.client.put("/api/naukri", json={"keywords": []})
    assert env.client.post("/api/naukri/run", json={"dry_run": True}).status_code == 400
    s = env.client.get("/api/naukri/run").json()
    assert s["available"] is True and s["running"] is False and s["agent"]["online"] is True


def test_agent_goes_offline_after_the_window(env, monkeypatch):
    setup(env)
    assert env.client.get("/api/naukri/run").json()["available"] is True
    real = naukri_runner._now()
    monkeypatch.setattr(naukri_runner, "_now", lambda: real + naukri_runner.ONLINE_WINDOW + 5)
    s = env.client.get("/api/naukri/run").json()
    assert s["available"] is False and "offline" in s["message"].lower()


def test_full_run_lifecycle(env):
    h = setup(env)
    r = env.client.post("/api/naukri/run", json={"dry_run": True})
    assert r.status_code == 200
    s = r.json()
    assert s["running"] and s["queued"] and s["state"] == "Waiting for PC"
    assert env.client.post("/api/naukri/run", json={"dry_run": True}).status_code == 409   # one at a time

    got = poll(env, h)["run"]
    assert got["dry_run"] is True and got["id"] == s["run_id"] and got["workspace"]
    assert got["config"]["search"]["keywords"] == ["AI Engineer"]
    assert poll(env, h, busy=True) == {"run": None}                                   # claimed exactly once
    s = env.client.get("/api/naukri/run").json()
    assert s["running"] and not s["queued"] and s["state"] == "Running"

    r = env.client.post("/api/agent/progress", headers=h, json={
        "run_id": got["id"], "stage": "Searching", "counts": {"applied": 0, "skipped": 2, "failed": 0, "dry_run": 1},
        "logs": [{"kind": "success", "msg": "Dry run match: Python Developer @ Acme"}]})
    assert r.json() == {"stop": False}
    s = env.client.get("/api/naukri/run").json()
    assert s["stage"] == "Searching" and s["counts"]["dry_run"] == 1
    assert any("Dry run match" in l["msg"] for l in s["logs"])
    seqs = [l["seq"] for l in s["logs"]]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

    r = env.client.post("/api/agent/finish", headers=h, json={
        "run_id": got["id"], "outcome": "completed", "message": "Run completed.", "summary": "Applied: 0 | skipped: 2",
        "session": "saved", "counts": {"applied": 0, "skipped": 2, "failed": 0, "dry_run": 1}})
    assert r.status_code == 200
    s = env.client.get("/api/naukri/run").json()
    assert not s["running"] and s["state"] == "Completed"
    assert env.client.get("/api/naukri").json()["status"]["last_summary"] == "Applied: 0 | skipped: 2"
    # persisted in Firestore, so a restart keeps it
    naukri_runner._RUNS.clear()
    assert env.client.get("/api/naukri/run").json()["state"] == "Completed"
    assert env.client.post("/api/naukri/run", json={"dry_run": True}).status_code == 200      # next run can start


def test_config_sent_to_the_pc_has_no_secrets(env):
    sec = db.get_secrets(UID)
    sec.update(naukri_username="me@x.com", naukri_password="S3cret-naukri!", nvidia_key="nvapi-key",
               gmail_refresh_token="REFRESH-TOKEN", gmail_can_read=True, naukri_imap_password="IMAP-PASS",
               gmail_client={"client_id": "cid", "client_secret": "CLIENT-SECRET"})
    db.save_secrets(UID, sec)
    h = setup(env, imap_user="me@x.com", profile={"expected_ctc_lpa": 7})
    env.client.post("/api/naukri/run", json={"dry_run": False})
    run = poll(env, h)["run"]
    blob = json.dumps(run)
    for secret in ("S3cret-naukri!", "REFRESH-TOKEN", "IMAP-PASS", "CLIENT-SECRET"):
        assert secret not in blob
    cfg = run["config"]
    assert cfg["mail"] == {"enabled": True, "provider": "remote"}
    assert cfg["account"]["password"] == "" and cfg["account"]["manual_login"] is True
    assert cfg["ai"]["api_key"] == "nvapi-key"                      # needed on the PC for form answers
    assert cfg["profile"]["expected_ctc_lpa"] == 7 and "root" not in cfg
    assert cfg["run"]["dry_run"] is False and cfg["run"]["max_applies_per_run"] == run["limit"]


def test_remote_mail_disabled_without_read_access(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    assert poll(env, h)["run"]["config"]["mail"] == {"enabled": False, "provider": "remote"}


# ------------------------------------------------------------------------------------------ stop paths
def test_stop_a_queued_run_cancels_it(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    s = env.client.post("/api/naukri/run/stop").json()
    assert not s["running"] and s["state"] == "Stopped" and "cancelled" in s["message"]
    assert poll(env, h) == {"run": None}


def test_stop_a_running_run_reaches_the_agent(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    rid = poll(env, h)["run"]["id"]
    s = env.client.post("/api/naukri/run/stop").json()
    assert s["running"] and s["stopping"] and s["state"] == "Stopping"
    assert env.client.post("/api/agent/progress", headers=h, json={"run_id": rid}).json() == {"stop": True}
    env.client.post("/api/agent/finish", headers=h, json={"run_id": rid, "outcome": "stopped", "message": "x"})
    s = env.client.get("/api/naukri/run").json()
    assert not s["running"] and s["state"] == "Stopped"


def test_stale_run_ids_are_refused(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    poll(env, h)
    assert env.client.post("/api/agent/progress", headers=h, json={"run_id": "nope"}).status_code == 409
    assert env.client.post("/api/agent/finish", headers=h, json={"run_id": "nope", "outcome": "completed"}).status_code == 409


# ----------------------------------------------------------------------------------------- time limits
def test_unclaimed_run_expires(env, monkeypatch):
    setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    real = naukri_runner._now()
    monkeypatch.setattr(naukri_runner, "_now", lambda: real + naukri_runner.QUEUE_TTL + 1)
    s = env.client.get("/api/naukri/run").json()
    assert not s["running"] and s["state"] == "Expired" and "5 minutes" in s["message"]


def test_lost_agent_fails_the_run_and_a_late_finish_corrects_it(env, monkeypatch):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": False})
    rid = poll(env, h)["run"]["id"]
    real = naukri_runner._now()
    monkeypatch.setattr(naukri_runner, "_now", lambda: real + naukri_runner.HEARTBEAT_TTL + 1)
    s = env.client.get("/api/naukri/run").json()
    assert not s["running"] and s["state"] == "Failed" and "Lost contact" in s["message"]
    monkeypatch.undo()
    r = env.client.post("/api/agent/finish", headers=h, json={"run_id": rid, "outcome": "completed", "message": "Run completed.",
                                                              "counts": {"applied": 3}})
    assert r.status_code == 200
    s = env.client.get("/api/naukri/run").json()
    assert s["state"] == "Completed" and s["counts"]["applied"] == 3


def test_agent_restart_mid_run_is_detected(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    poll(env, h)
    assert poll(env, h, busy=False) == {"run": None}                  # a busy agent never polls; this one lost its run
    s = env.client.get("/api/naukri/run").json()
    assert s["state"] == "Failed" and "restarted" in s["message"]


def test_disconnecting_stops_an_active_run(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    poll(env, h)
    env.client.delete("/api/naukri/agent")
    s = env.client.get("/api/naukri/run").json()
    assert not s["running"] and "disconnected" in s["message"]


# ------------------------------------------------------------------------------------ daily allowance
def test_daily_allowance_is_enforced_across_runs(env):
    h = setup(env, max_per_run=3, max_per_day=5)
    def one_run(applied):
        env.client.post("/api/naukri/run", json={"dry_run": False})
        run = poll(env, h)["run"]
        env.client.post("/api/agent/finish", headers=h, json={"run_id": run["id"], "outcome": "completed",
                                                              "counts": {"applied": applied}})
        return run
    assert one_run(3)["limit"] == 3
    assert one_run(2)["limit"] == 2                                   # 5 - 3 already applied today
    r = env.client.post("/api/naukri/run", json={"dry_run": False})
    assert r.status_code == 400 and "used up" in r.text
    assert env.client.post("/api/naukri/run", json={"dry_run": True}).status_code == 200   # dry runs never count


# ----------------------------------------------------------------------------------- input hygiene
def test_progress_input_is_sanitised_and_bounded(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    rid = poll(env, h)["run"]["id"]
    for _ in range(6):
        env.client.post("/api/agent/progress", headers=h, json={"run_id": rid, "logs": [
            {"kind": "bogus", "msg": "a\x00b\x1b[31m<script>"} for _ in range(100)]})
    logs = env.client.get("/api/naukri/run").json()["logs"]
    assert len(logs) == naukri_runner.LOG_LIMIT
    assert all(l["kind"] in naukri_runner.KINDS for l in logs)
    assert all("\x00" not in l["msg"] and "\x1b" not in l["msg"] for l in logs)
    too_many = [{"kind": "muted", "msg": "x"}] * 101
    assert env.client.post("/api/agent/progress", headers=h, json={"run_id": rid, "logs": too_many}).status_code == 422
    r = env.client.post("/api/agent/progress", headers=h, json={"run_id": rid, "counts": {"applied": 10**9}})
    assert env.client.get("/api/naukri/run").json()["counts"]["applied"] == 100000


# -------------------------------------------------------------------------------- mail + resume proxy
class FakeBox:
    enabled = True
    def __init__(self, hit=None, error=None):
        self.hit, self.error, self.calls = hit, error, []
    def find(self, kind, since, senders, host_hint, used):
        self.calls.append((kind, list(used)))
        if self.error:
            from naukri_bot.mailbox import MailError
            raise MailError(self.error)
        return self.hit


def test_mail_peek_only_during_the_matching_run(env):
    h = setup(env)
    body = lambda rid, kind="code": {"run_id": rid, "kind": kind, "since": time.time() - 30}
    assert env.client.post("/api/agent/mail/peek", headers=h, json=body("x")).status_code == 403
    env.client.post("/api/naukri/run", json={"dry_run": True})
    rid = poll(env, h)["run"]["id"]
    assert env.client.post("/api/agent/mail/peek", headers=h, json=body("other")).status_code == 403
    naukri_agent_api._MAILBOXES[UID] = (rid, FakeBox(hit=("123456", "m1")))
    r = env.client.post("/api/agent/mail/peek", headers=h, json={**body(rid), "used": ["m0"]})
    assert r.json() == {"enabled": True, "value": "123456", "uid": "m1"}
    naukri_agent_api._MAILBOXES[UID] = (rid, FakeBox())
    assert env.client.post("/api/agent/mail/peek", headers=h, json=body(rid)).json() == {"enabled": True}
    naukri_agent_api._MAILBOXES[UID] = (rid, FakeBox(error="Gmail is connected for sending only"))
    assert "sending only" in env.client.post("/api/agent/mail/peek", headers=h, json=body(rid)).json()["error"]
    assert env.client.post("/api/agent/mail/peek", headers=h, json={**body(rid), "kind": "sql"}).status_code == 422


def test_mail_peek_without_mail_access_reports_disabled(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    rid = poll(env, h)["run"]["id"]
    r = env.client.post("/api/agent/mail/peek", headers=h, json={"run_id": rid, "kind": "code", "since": time.time()})
    assert r.json() == {"enabled": False}


def test_resume_download_needs_an_active_run(env):
    h = setup(env)
    assert env.client.get("/api/agent/resume", headers=h).status_code == 403
    db.update_user(UID, {"resume": {"name": "My Résumé (1).pdf", "path": f"{UID}/r.pdf", "size": 4, "updated_at": "t"}})
    env.storage.files[(config.RESUME_BUCKET, f"{UID}/r.pdf")] = b"%PDF"
    env.client.post("/api/naukri/run", json={"dry_run": True})
    run = poll(env, h)["run"]
    assert run["resume"]["name"] == "My Résumé (1).pdf"
    r = env.client.get("/api/agent/resume", headers=h)
    assert r.content == b"%PDF" and r.headers["x-filename"] == "My_R_sum_1_.pdf"


# ------------------------------------------------------------------------------- shared event mapping
def test_describe_maps_only_known_events():
    d = web_progress.describe
    assert d({"stage": "Searching"})["logs"][0][0] == "head"
    assert d({"stage": "Finished"})["finished"] is True
    assert d({"stage": "Step", "step": "login_manual"})["logs"][0][0] == "warn"
    assert d({"stage": "Step", "step": "<script>"}) == {} and d({"stage": "Nope"}) == {} and d("x") == {}
    assert d({"stage": "Counts", "applied": 10**9, "skipped": -4})["counts"] == {"applied": 100000, "skipped": 0, "failed": 0, "dry_run": 0}
    assert d({"stage": "Counts", "applied": "x"}) == {}
    assert d({"stage": "LoginDiagnostic", "reason": "challenge"})["login_error"] == "challenge"
    assert d({"stage": "LoginDiagnostic", "reason": "made up"}) == {}
    job = d({"stage": "Job", "status": "applied", "title": "Dev\x00" + "x" * 300, "company": "Acme"})["logs"][0]
    assert job[0] == "success" and job[1].startswith("Applied: Dev") and len(job[1]) < 200 and "\x00" not in job[1]
    assert d({"stage": "Job", "status": "weird", "title": "T"}) == {}
    assert d({"stage": "Session", "state": "needs_login"})["session"] == "needs_login"


# ------------------------------------------------------------------ the agent against the real API
def run_agent_job(env, token, mode, monkeypatch, tmp_path, dry=True, **kw):
    monkeypatch.setenv("FAKE_MODE", mode)
    env.client.post("/api/naukri/run", json={"dry_run": dry})
    client = agent_client_for(env, token)
    run = client.poll()["run"]
    assert run
    return client, run_job(client, run, str(tmp_path), echo=lambda *_: None, command=fake_cmd,
                           flush_every=0.2, heartbeat_every=0.5, **kw)


def test_agent_runs_a_job_and_reports_it(env, tmp_path, monkeypatch):
    _, token, h = pair(env)
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"]})
    online(env, h)
    client, outcome = run_agent_job(env, token, "complete", monkeypatch, tmp_path, dry=False)
    assert outcome == "completed"
    s = env.client.get("/api/naukri/run").json()
    assert s["state"] == "Completed" and s["counts"]["applied"] == 2 and not s["running"]
    texts = [l["msg"] for l in s["logs"]]
    assert "Applied: Python Developer @ Acme" in texts
    assert any(t.startswith("Skipped: Intern") for t in texts)
    assert all("\x00" not in t for t in texts)
    assert "Applied: 2" in s["message"]
    assert env.client.get("/api/naukri").json()["status"]["session"] == "saved"
    # the secrets file was removed and today's allowance counts the 2 applications
    assert not list(Path(tmp_path).rglob(".run-*.json"))
    assert db.get_user(UID)["naukri_budget"]["applied"] == 2


def test_agent_stop_kills_the_browser_worker(env, tmp_path, monkeypatch):
    _, token, h = pair(env)
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"]})
    online(env, h)
    threading.Timer(2.0, lambda: naukri_runner.stop(UID)).start()
    t0 = time.time()
    _, outcome = run_agent_job(env, token, "slow", monkeypatch, tmp_path)
    assert time.time() - t0 < 30                                       # the worker sleeps for 120 s: it was killed
    assert outcome == "stopped"
    s = env.client.get("/api/naukri/run").json()
    assert s["state"] == "Stopped" and not s["running"]


def test_agent_reports_login_needed_and_blocks(env, tmp_path, monkeypatch):
    _, token, h = pair(env)
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"]})
    online(env, h)
    _, outcome = run_agent_job(env, token, "login", monkeypatch, tmp_path)
    assert outcome == "login_needed"
    s = env.client.get("/api/naukri/run").json()
    assert s["state"] == "Login needed" and "log in to Naukri in the Chrome window" in s["message"]
    assert env.client.get("/api/naukri").json()["status"]["session"] == "needs_login"
    _, outcome = run_agent_job(env, token, "challenge", monkeypatch, tmp_path)
    s = env.client.get("/api/naukri/run").json()
    assert outcome == "blocked" and s["state"] == "Verification required" and s["login_error"] == "challenge"


def test_agent_reports_a_crashing_worker(env, tmp_path, monkeypatch):
    _, token, h = pair(env)
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"]})
    online(env, h)
    _, outcome = run_agent_job(env, token, "crash", monkeypatch, tmp_path)
    s = env.client.get("/api/naukri/run").json()
    assert outcome == "failed" and s["state"] == "Failed" and "Chrome exited during startup" in s["message"]


def test_agent_time_limit(env, tmp_path, monkeypatch):
    _, token, h = pair(env)
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"]})
    online(env, h)
    _, outcome = run_agent_job(env, token, "slow", monkeypatch, tmp_path, max_seconds=2)
    assert outcome == "timeout"
    assert env.client.get("/api/naukri/run").json()["state"] == "Timed out"


def test_agent_client_maps_errors(env):
    _, token, h = pair(env)
    ok = agent_client_for(env, token)
    assert ok.hello()["ok"]
    bad = agent_client_for(env, token + "x")
    with pytest.raises(agent_client.Unauthorized):
        bad.poll()
    with pytest.raises(agent_client.Conflict):
        ok.progress("not-a-run", [], "", None, "")

    class Down:
        def request(self, *a, **k):
            import requests
            raise requests.ConnectionError("down")
    with pytest.raises(agent_client.NetworkError):
        agent_client.ServerClient("http://x", token, session=Down()).poll()


def test_remote_mailbox_polls_the_server(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    answers = iter([{"enabled": True}, {"enabled": True, "value": "654321", "uid": "m9"}])
    seen = []

    class C:
        def mail_peek(self, run_id, kind, since, senders, host_hint, used):
            seen.append((run_id, kind, list(used)))
            return next(answers)
    box = RemoteMailbox(C(), "run1", poll_seconds=0)
    assert box.wait_for_code(time.time()) == "654321"
    assert seen == [("run1", "code", []), ("run1", "code", [])] and box.used == ["m9"]
    assert RemoteMailbox(C(), "run1", enabled=False).wait_for_code(0) is None

    class Off:
        def mail_peek(self, *a):
            return {"enabled": False}
    b = RemoteMailbox(Off(), "r")
    assert b.wait_for_link(0, "naukri.com") is None and "not available" in b.error


def test_resume_is_fetched_once_per_version(env, tmp_path, monkeypatch):
    _, token, h = pair(env)
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"]})
    online(env, h)
    db.update_user(UID, {"resume": {"name": "cv.pdf", "path": f"{UID}/cv.pdf", "size": 4, "updated_at": "t1"}})
    env.storage.files[(config.RESUME_BUCKET, f"{UID}/cv.pdf")] = b"%PDF"
    from agent.runner import prepare_resume
    client = agent_client_for(env, token)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    run = client.poll()["run"]
    cfg = run["config"]
    prepare_resume(client, run, str(tmp_path), cfg, print)
    path = cfg["profile"]["resume_path"]
    assert open(path, "rb").read() == b"%PDF"
    calls = []
    monkeypatch.setattr(client, "resume", lambda: calls.append(1) or b"x")
    cfg2 = {"profile": {}}
    prepare_resume(client, run, str(tmp_path), cfg2, print)
    assert cfg2["profile"]["resume_path"] == path and not calls


# ------------------------------------------------------------------------- free-tier friendliness
def test_idle_polling_barely_touches_firestore(env, monkeypatch):
    h = setup(env)
    calls = []
    for name in ("get_private", "set_private", "get_user", "update_user", "get_secrets"):
        orig = getattr(db, name)
        monkeypatch.setattr(db, name, lambda *a, _o=orig, _n=name, **k: calls.append(_n) or _o(*a, **k))
    for _ in range(60):                                 # 5 minutes of an idle agent and an open website tab
        poll(env, h)
        env.client.get("/api/naukri/run")
        env.client.get("/api/naukri/agent")
    assert len(calls) <= 3, calls                       # not one Firestore operation per poll


def test_a_user_who_never_ran_costs_one_read(env, monkeypatch):
    reads = []
    orig = db.get_private
    monkeypatch.setattr(db, "get_private", lambda *a, **k: reads.append(a[1:]) or orig(*a, **k))
    for _ in range(25):
        env.client.get("/api/naukri/run")
    assert len(reads) <= 2, reads


def test_run_survives_a_server_restart_mid_run(env):
    h = setup(env)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    rid = poll(env, h)["run"]["id"]
    env.client.post("/api/agent/progress", headers=h, json={"run_id": rid, "stage": "Searching",
                                                            "logs": [{"kind": "muted", "msg": "before restart"}]})
    for d in (naukri_runner._RUNS, naukri_runner._SAVED, naukri_runner._AGENTS, naukri_runner._PRESENCE_SAVED):
        d.clear()                                        # what a Render restart does to the in-memory state
    r = env.client.post("/api/agent/progress", headers=h, json={"run_id": rid, "logs": [{"kind": "muted", "msg": "after restart"}]})
    assert r.status_code == 200 and r.json() == {"stop": False}
    msgs = [l["msg"] for l in env.client.get("/api/naukri/run").json()["logs"]]
    assert "after restart" in msgs
    env.client.post("/api/agent/finish", headers=h, json={"run_id": rid, "outcome": "completed"})
    assert env.client.get("/api/naukri/run").json()["state"] == "Completed"
