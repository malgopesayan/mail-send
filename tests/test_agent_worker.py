"""agent/worker.py with the real server-built config, the real event protocol and exit codes.
Only the browser (create_driver) and the page-driving bot (NaukriBot) are replaced: no Chrome is needed."""
import json
from collections import Counter

import pytest

from naukri_bot import web_progress
import naukri_bot.browser as browser_mod
import naukri_bot.naukri as naukri_mod
from agent import worker
from agent.remote_mail import RemoteMailbox
from conftest import UID
from test_agent import online, pair, poll


@pytest.fixture(autouse=True)
def _events_off():
    yield
    web_progress._enabled = False


def events(capsys):
    out = []
    for line in capsys.readouterr().out.splitlines():
        if line.startswith("NAUKRI_EVENT "):
            out.append(json.loads(line[len("NAUKRI_EVENT "):]))
    return out


@pytest.fixture
def cfg_file(env, tmp_path, monkeypatch):
    """The config exactly as the server sends it to the agent, written the way the agent writes it."""
    env.client.put("/api/naukri", json={"keywords": ["AI Engineer"], "locations": ["Pune"]})
    _, token, h = pair(env)
    online(env, h)
    env.client.post("/api/naukri/run", json={"dry_run": True})
    run = poll(env, h)["run"]
    cfg = run["config"]
    cfg["root"] = str(tmp_path / "data")
    path = tmp_path / ".run.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setenv("JM_SERVER", "https://example.onrender.com")
    monkeypatch.setenv("JM_TOKEN", token)
    monkeypatch.setenv("JM_RUN_ID", run["id"])
    return path


class FakeDriver:
    quit_called = False

    def quit(self):
        FakeDriver.quit_called = True


def fake_bot(login="ok", run="ok"):
    class FakeBot:
        stats = Counter(applied=2, skipped=1)

        def __init__(self, driver, cfg, ai, mailbox=None):
            FakeBot.mailbox, FakeBot.cfg = mailbox, cfg

        def ensure_login(self):
            if login == "needed":
                raise naukri_mod.NeedLogin("nope")

        def run_once(self):
            if run == "lost":
                raise naukri_mod.NeedLogin("session lost")

        def summary(self):
            return "Applied: 2 | skipped: 1\nsecond line"
    return FakeBot


def test_worker_happy_path(cfg_file, monkeypatch, capsys):
    FakeDriver.quit_called = False
    monkeypatch.setattr(browser_mod, "create_driver", lambda cfg, plain=False: FakeDriver())
    bot = fake_bot()
    monkeypatch.setattr(naukri_mod, "NaukriBot", bot)
    assert worker.main(str(cfg_file)) == 0
    ev = events(capsys)
    stages = [e["stage"] for e in ev]
    assert stages[:3] == ["Preparing", "Starting browser", "Step"]
    for want in ("Checking login", "Session", "Searching", "Counts", "Summary", "Finished"):
        assert want in stages
    assert next(e for e in ev if e["stage"] == "Counts")["applied"] == 2
    assert next(e for e in ev if e["stage"] == "Summary")["text"] == "Applied: 2 | skipped: 1"
    assert FakeDriver.quit_called and not cfg_file.exists()                   # browser closed, secrets file deleted
    cfg = bot.cfg
    assert cfg["search"]["keywords"] == ["AI Engineer"] and cfg["run"]["dry_run"] is True
    assert "healing" in cfg and cfg["external"]["enabled"] in (True, False)    # defaults merged for keys the server omits
    assert isinstance(bot.mailbox, RemoteMailbox) and bot.mailbox.enabled is False   # no Gmail read access in this test
    assert bot.mailbox.run_id


def test_worker_login_needed_before_any_job(cfg_file, monkeypatch, capsys):
    monkeypatch.setattr(browser_mod, "create_driver", lambda cfg, plain=False: FakeDriver())
    monkeypatch.setattr(naukri_mod, "NaukriBot", fake_bot(login="needed"))
    assert worker.main(str(cfg_file)) == 3
    ev = events(capsys)
    assert {"stage": "Session", "state": "needs_login"} in ev and "Searching" not in [e["stage"] for e in ev]


def test_worker_session_lost_mid_run(cfg_file, monkeypatch, capsys):
    monkeypatch.setattr(browser_mod, "create_driver", lambda cfg, plain=False: FakeDriver())
    monkeypatch.setattr(naukri_mod, "NaukriBot", fake_bot(run="lost"))
    assert worker.main(str(cfg_file)) == 2
    assert {"stage": "Session", "state": "needs_login"} in events(capsys)


def test_worker_falls_back_to_the_standard_driver(cfg_file, monkeypatch, capsys):
    calls = []

    def create(cfg, plain=False):
        calls.append(cfg["run"]["use_undetected_chromedriver"])
        if len(calls) == 1:
            raise RuntimeError("undetected driver could not be patched")
        return FakeDriver()
    monkeypatch.setattr(browser_mod, "create_driver", create)
    monkeypatch.setattr(naukri_mod, "NaukriBot", fake_bot())
    assert worker.main(str(cfg_file)) == 0
    assert calls == [True, False]


def test_worker_reports_a_browser_that_cannot_start(cfg_file, monkeypatch, capsys):
    def create(cfg, plain=False):
        raise RuntimeError("Chrome instance exited")
    monkeypatch.setattr(browser_mod, "create_driver", create)
    assert worker.main(str(cfg_file)) == 1
    assert {"stage": "Error", "error": "browser_start"} in events(capsys)
    assert not cfg_file.exists()


def test_worker_without_keywords_does_not_open_a_browser(cfg_file, monkeypatch, capsys):
    cfg = json.loads(cfg_file.read_text())
    cfg["search"]["keywords"] = []
    cfg_file.write_text(json.dumps(cfg))
    opened = []
    monkeypatch.setattr(browser_mod, "create_driver", lambda cfg, plain=False: opened.append(1) or FakeDriver())
    assert worker.main(str(cfg_file)) == 1 and not opened
