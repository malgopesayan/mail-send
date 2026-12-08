"""Login behaviour in real Chrome against the fake Naukri: login once -> remembered -> headless, OTP from the mailbox."""
import os
import stat
import threading
import time

import pytest

from naukri_bot import naukri, session, settings
from naukri_bot.mailbox import Mailbox
from naukri_bot.tests.mock_site import STATE, app


class NoAI:
    enabled = False
    calls = 0


class FakeSource:
    """Stands in for Gmail/IMAP. `mails` = list of (sender, subject, text); each becomes visible only once `release()` ran."""
    def __init__(self):
        self.mails, self.visible = [], False

    def recent(self, since, limit=15):
        from naukri_bot.mailbox import _Msg
        if not self.visible:
            return []
        return [_Msg(f"id{i}", time.time(), s, sub, t) for i, (s, sub, t) in enumerate(self.mails)]


@pytest.fixture(scope="module")
def server():
    t = threading.Thread(target=lambda: app.run(port=5098, use_reloader=False), daemon=True)
    t.start()
    time.sleep(1.2)
    yield "http://127.0.0.1:5098"


@pytest.fixture
def make_cfg(server, tmp_path, monkeypatch):
    monkeypatch.setattr(naukri, "HOME", server + "/")
    monkeypatch.setattr(naukri, "LOGIN_URL", server + "/nlogin/login")
    monkeypatch.setattr(session, "DOMAIN_KEY", "127.0.0.1")
    STATE.update(otp_required=False, otp="123456", login_ok=0)

    def make(sub="u1", **run):
        cfg = settings.load(path="", profile="t")
        cfg["root"] = str(tmp_path / sub)
        os.makedirs(cfg["root"] + "/all excels", exist_ok=True)
        cfg["run"].update(delay_between_actions=[0.05, 0.1], login_wait_seconds=4, headless=True, **run)
        cfg["account"].update(username="me@x.com", password="secret", manual_login=False)
        return cfg
    return make


def start(cfg, mailbox=None):
    from naukri_bot.browser import create_driver
    d = create_driver(cfg, plain=True)
    return d, naukri.NaukriBot(d, cfg, NoAI(), mailbox=mailbox)


def test_login_once_then_never_again_even_headless_with_fresh_profile(make_cfg, tmp_path):
    from naukri_bot.browser import close_driver
    cfg = make_cfg()
    d, bot = start(cfg)
    try:
        bot.ensure_login()                        # scripted login (headless): saves the session
    finally:
        close_driver(d)
    assert STATE["login_ok"] == 1
    path = session.session_path(cfg)
    assert os.path.exists(path) and stat.S_IMODE(os.stat(path).st_mode) == 0o600

    # next run: NO credentials, a brand-new empty Chrome profile (cookie was a session cookie anyway) -> restored from session.json
    cfg2 = make_cfg()                             # same data dir -> same session.json
    cfg2["account"].update(username="", password="", manual_login=True)
    cfg2["run"]["profile_dir"] = str(tmp_path / "other-profile")
    d, bot = start(cfg2)
    try:
        bot.ensure_login()
        assert bot.logged_in()
    finally:
        close_driver(d)
    assert STATE["login_ok"] == 1, "must not log in a second time"


def test_headless_without_login_gives_clear_error(make_cfg):
    from naukri_bot.browser import close_driver
    cfg = make_cfg(sub="nobody")
    cfg["account"].update(username="", password="", manual_login=True)
    d, bot = start(cfg)
    try:
        with pytest.raises(naukri.NeedLogin) as e:
            bot.ensure_login()
    finally:
        close_driver(d)
    assert "--login" in str(e.value)


def test_wrong_password_stops_quickly(make_cfg):
    from naukri_bot.browser import close_driver
    cfg = make_cfg(sub="wrong")
    cfg["account"]["password"] = "nope"
    d, bot = start(cfg)
    t0 = time.time()
    try:
        with pytest.raises(naukri.NeedLogin):
            bot.ensure_login()
    finally:
        close_driver(d)
    assert time.time() - t0 < 40
    assert not session.has_saved_session(cfg)


def test_otp_is_read_from_mailbox(make_cfg):
    from naukri_bot.browser import close_driver
    STATE.update(otp_required=True, otp="482913")
    cfg = make_cfg(sub="otp")
    src = FakeSource()
    src.mails = [("Naukri <info@naukri.com>", "Your Naukri OTP", "Your OTP is 482913. Valid for 10 minutes. Do not share it.")]
    cfg["mail"]["poll_seconds"], cfg["mail"]["wait_seconds"] = 0.3, 20
    mb = Mailbox(cfg, source=src)
    threading.Timer(2.0, lambda: setattr(src, "visible", True)).start()     # the mail "arrives" while the bot waits
    d, bot = start(cfg, mailbox=mb)
    try:
        bot.ensure_login()
        assert bot.logged_in()
    finally:
        close_driver(d)
    assert session.has_saved_session(cfg)


def test_otp_without_mailbox_fails_cleanly(make_cfg):
    from naukri_bot.browser import close_driver
    STATE.update(otp_required=True, otp="111111")
    cfg = make_cfg(sub="otp2")
    d, bot = start(cfg, mailbox=Mailbox(cfg))          # nothing configured -> disabled
    try:
        with pytest.raises(naukri.NeedLogin):
            bot.ensure_login()
    finally:
        close_driver(d)


def test_headless_user_agent_has_no_headless_word(make_cfg):
    from naukri_bot.browser import close_driver, create_driver
    cfg = make_cfg(sub="ua")
    d = create_driver(cfg, plain=True)
    try:
        d.get("about:blank")
        assert "Headless" not in d.execute_script("return navigator.userAgent")
    finally:
        close_driver(d)
