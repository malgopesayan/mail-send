"""Naukri settings API, the optional Gmail read permission and the link between mail-send and naukri_bot."""
import gmail_service as gm
import db
import crypto
from conftest import UID


def test_settings_roundtrip_and_password_never_returned(env):
    r = env.client.put("/api/naukri", json={
        "username": "me@x.com", "password": "S3cret!", "keywords": ["AI Engineer", " ", "Python Developer"],
        "locations": ["Pune"], "headless": True, "max_per_run": 10, "max_per_day": 30,
        "profile": {"expected_ctc_lpa": 7, "skills": ["Python", "FastAPI"]}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["settings"]["headless"] is True and body["settings"]["keywords"] == ["AI Engineer", "Python Developer"]
    assert body["settings"]["profile"]["expected_ctc_lpa"] == 7
    assert body["account"] == {"username": "me@x.com", "password_saved": True, "imap_password_saved": False, "imap_password": ""}
    assert "S3cret!" not in r.text
    assert db.get_secrets(UID)["naukri_password"] == "S3cret!"          # stored (encrypted at rest by db.save_secrets)
    # later save without a password keeps it; empty string removes it
    env.client.put("/api/naukri", json={"headless": False})
    assert db.get_secrets(UID)["naukri_password"] == "S3cret!"
    r = env.client.put("/api/naukri", json={"password": ""})
    assert r.json()["account"]["password_saved"] is False


def test_limits_validated(env):
    assert env.client.put("/api/naukri", json={"max_per_run": 50, "max_per_day": 10}).status_code == 400
    assert env.client.put("/api/naukri", json={"max_per_run": 500}).status_code == 422


def test_secrets_are_encrypted_in_firestore(env):
    env.client.put("/api/naukri", json={"password": "S3cret!"})
    raw = str(env.fs.dump()) if hasattr(env.fs, "dump") else str(vars(env.fs))
    assert "S3cret!" not in raw


def test_gmail_read_permission_is_optional(env, monkeypatch):
    import config
    monkeypatch.setattr(config, "GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "GOOGLE_OAUTH_CLIENT_SECRET", "sec")
    plain = env.client.get("/api/gmail/auth-url").json()["url"]
    read = env.client.get("/api/gmail/auth-url?read=true").json()["url"]
    assert "gmail.send" in plain and "gmail.readonly" not in plain          # sending flow unchanged
    assert "gmail.send" in read and "gmail.readonly" in read

    monkeypatch.setattr(gm, "exchange_code_ex", lambda c, code: {"refresh_token": "R", "email": "me@x.com", "can_read": True})
    state = crypto.sign_state(UID)
    r = env.client.get(f"/api/gmail/callback?code=abc&state={state}", follow_redirects=False)
    assert r.status_code in (302, 307) and "gmail=connected" in r.headers["location"]
    assert db.get_secrets(UID)["gmail_can_read"] is True
    assert env.client.get("/api/naukri").json()["mail"] == {"gmail_connected": True, "gmail_can_read": True}
    assert env.client.get("/api/me").json()["gmail"]["can_read"] is True

    # reconnecting WITHOUT the read permission clears the flag; disconnect clears everything
    monkeypatch.setattr(gm, "exchange_code_ex", lambda c, code: {"refresh_token": "R2", "email": "me@x.com", "can_read": False})
    env.client.get(f"/api/gmail/callback?code=abc&state={state}", follow_redirects=False)
    assert db.get_secrets(UID)["gmail_can_read"] is False
    env.client.post("/api/gmail/disconnect")
    assert "gmail_can_read" not in db.get_secrets(UID)


def test_exchange_code_keeps_old_signature(monkeypatch):
    class R:
        ok = True
        def __init__(s, j): s._j = j
        def json(s): return s._j
    calls = iter([R({"refresh_token": "r", "access_token": "a", "scope": "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly"}),
                  R({"email": "me@x.com"})])
    monkeypatch.setattr(gm.requests, "post", lambda *a, **k: next(calls))
    monkeypatch.setattr(gm.requests, "get", lambda *a, **k: next(calls))
    assert gm.exchange_code({"client_id": "c", "client_secret": "s"}, "code") == ("r", "me@x.com")


def test_bridge_builds_bot_config_from_user(env, tmp_path, monkeypatch):
    from naukri_bot import bridge, settings
    monkeypatch.setattr(settings, "DATA_HOME", str(tmp_path))
    db.update_user(UID, {"candidate": {"name": "Sayan Malgope", "email": "s@x.com", "phone": "8670096239"},
                         "resume": {"name": "Sayan_Resume.pdf", "path": f"{UID}/r.pdf", "size": 3, "updated_at": "t1"},
                         "settings": {"nvidia_chat_model": "nvidia/test-model"}})
    sec = db.get_secrets(UID)
    sec.update(nvidia_key="nvapi-test", naukri_username="me@x.com", naukri_password="pw",
               gmail_refresh_token="RT", gmail_can_read=True, gmail_client={"client_id": "cid", "client_secret": "cs"})
    db.save_secrets(UID, sec)
    db.update_user(UID, {"naukri": {"keywords": ["AI Engineer"], "headless": True, "max_per_day": 12, "max_per_run": 5,
                                     "profile": {"expected_ctc_lpa": 7}}})

    class St:
        @staticmethod
        def download(bucket, path): return b"%PDF"
    cfg = bridge.build_cfg(UID, db=db, storage=St)
    assert cfg["ai"]["api_key"] == "nvapi-test" and cfg["ai"]["model"] == "nvidia/test-model"
    assert cfg["search"]["keywords"] == ["AI Engineer"] and cfg["run"]["headless"] is True
    assert cfg["run"]["max_applies_per_day"] == 12
    assert cfg["profile"]["first_name"] == "Sayan" and cfg["profile"]["last_name"] == "Malgope"
    assert cfg["profile"]["expected_ctc_lpa"] == 7 and cfg["profile"]["email"] == "s@x.com"
    assert cfg["account"]["username"] == "me@x.com" and cfg["account"]["manual_login"] is False
    m = cfg["mail"]
    assert m["gmail_refresh_token"] == "RT" and m["gmail_client_id"] == "cid"
    assert cfg["root"].startswith(str(tmp_path)) and cfg["root"].endswith(UID)
    assert open(cfg["profile"]["resume_path"], "rb").read() == b"%PDF"

    # no read permission -> the mailbox stays off (sending-only token cannot read mail)
    sec = db.get_secrets(UID); sec["gmail_can_read"] = False; db.save_secrets(UID, sec)
    from naukri_bot.mailbox import Mailbox
    assert Mailbox(bridge.build_cfg(UID, db=db, storage=St)).enabled is False


def test_status_report(env):
    from naukri_bot import bridge
    bridge.report(db, UID, session="needs_login", last_error="x")
    assert env.client.get("/api/naukri").json()["status"]["session"] == "needs_login"


def test_web_run_unavailable(env, monkeypatch):
    import naukri_runner
    monkeypatch.setattr(naukri_runner, "available", lambda: False)
    assert env.client.get("/api/naukri/run").json()["available"] is False
    assert env.client.post("/api/naukri/run", json={"dry_run": True}).status_code == 503


def test_web_run_requires_credentials(env, monkeypatch):
    import naukri_runner
    monkeypatch.setattr(naukri_runner, "available", lambda: True)
    with naukri_runner._LOCK:
        naukri_runner._RUNS.clear()
    assert env.client.post("/api/naukri/run", json={"dry_run": True}).status_code == 400
    assert env.client.post("/api/naukri/run/stop").json()["running"] is False


def test_web_run_requests_password_without_session(env, monkeypatch, tmp_path):
    import naukri_runner
    monkeypatch.setattr(naukri_runner, "available", lambda: True)
    monkeypatch.setattr(naukri_runner, "web_data_dir", lambda uid, username: str(tmp_path))
    with naukri_runner._LOCK:
        naukri_runner._RUNS.clear()
    env.client.put("/api/naukri", json={"username": "me@example.com", "keywords": ["AI Engineer"]})
    response = env.client.post("/api/naukri/run", json={"dry_run": True})
    assert response.status_code == 428
    assert not db.get_secrets(UID).get("naukri_password")


def test_web_session_isolation():
    from naukri_bot.settings import web_data_dir
    assert web_data_dir("a", "a@example.com") != web_data_dir("b", "a@example.com")
    assert web_data_dir("a", "a@example.com") != web_data_dir("a", "b@example.com")


def test_web_password_not_saved(env, monkeypatch):
    import naukri_runner
    seen = []
    monkeypatch.setattr(naukri_runner, "start", lambda uid, dry, password: seen.append((uid, dry, password)) or {"running": True})
    response = env.client.post("/api/naukri/run", json={"dry_run": True, "password": "one-time-password"})
    assert response.status_code == 200
    assert seen == [(UID, True, "one-time-password")]
    assert "one-time-password" not in response.text
    assert not db.get_secrets(UID).get("naukri_password")


def test_web_error_classification():
    from naukri_bot.web_progress import classify
    assert classify(RuntimeError("No usable sandbox!")) == "sandbox"
    assert classify(RuntimeError("Chrome instance exited")) == "browser_start"
    assert classify(RuntimeError("Cannot allocate memory")) == "memory"
    assert classify(RuntimeError("secret token example")) == "unexpected"


def test_web_console_log_is_bounded_and_ordered():
    import naukri_runner
    rec = {}
    for i in range(405):
        naukri_runner._log(rec, "muted", f"Step {i}")
    assert len(rec["logs"]) == 400
    assert rec["logs"][0]["seq"] == 6
    assert rec["logs"][-1]["seq"] == 405
    assert rec["logs"][-1]["kind"] == "muted"


def test_web_navigation_retries_once(monkeypatch):
    from selenium.common.exceptions import TimeoutException
    from naukri_bot import browser
    class Driver:
        calls = 0
        def get(self, url):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutException("slow page")
        def execute_script(self, script):
            pass
    driver = Driver()
    monkeypatch.setattr(browser.time, "sleep", lambda n: None)
    monkeypatch.setattr(browser, "human_sleep", lambda n: None)
    browser.go(driver, "https://example.com", {"run": {"standard_browser": True, "delay_between_actions": [0, 0]}})
    assert driver.calls == 2


def test_web_login_page_classification():
    from naukri_bot.login_dom import allowed_login_origin, classify_page
    assert allowed_login_origin("https://www.naukri.com/nlogin/login")
    assert not allowed_login_origin("https://www.naukri.com.example.org/login")
    assert not allowed_login_origin("http://www.naukri.com/login")
    assert classify_page("Access Denied", "") == "access_denied"
    assert classify_page("Just a moment", "") == "challenge"
    assert classify_page("Naukri Login", "Email ID / Username Password") == "normal"


def test_web_login_form_wait_does_not_enter_credentials(monkeypatch):
    from naukri_bot.login_dom import wait_for_form
    class Driver:
        current_url = "https://www.naukri.com/nlogin/login"
        title = "Access Denied"
        def execute_script(self, script):
            return "Request blocked"
        def find_elements(self, *args):
            raise AssertionError("No form lookup on blocked page")
    assert wait_for_form(Driver(), timeout=0) == (None, None, "access_denied")


def test_web_block_reason_visible_to_owner(monkeypatch):
    import naukri_runner
    monkeypatch.setattr(naukri_runner, "_RUNS", {"owner": {
        "state": "Access blocked", "login_error": "access_denied", "running": False
    }})
    assert naukri_runner.status("owner")["login_error"] == "access_denied"
    assert naukri_runner.status("other")["login_error"] == ""
    assert not naukri_runner.status("owner")["prompt_password"]
