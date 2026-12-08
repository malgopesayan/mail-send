import json
import os
import time

from naukri_bot import session, settings
from naukri_bot.mailbox import Mailbox, extract_code, extract_link, html_to_text


def test_extract_code_prefers_keyword_and_ignores_years():
    assert extract_code("Your OTP is 482913. Valid for 10 minutes") == "482913"
    assert extract_code("Hello! Use verification code: 7731 to continue") == "7731"
    assert extract_code("<b>Code</b>\n\n 123456") == "123456"
    assert extract_code("Offer valid until 2027, call 98765 43210") is None
    assert extract_code("") is None


def test_extract_link_only_https_on_expected_host():
    text = ("Hi, confirm: https://careers.acme.com/verify?token=abc123 .\n"
            "unsub https://careers.acme.com/unsubscribe?x=1 evil https://evil.example/verify?t=1 http://careers.acme.com/verify?t=2")
    assert extract_link(text, "acme.com") == "https://careers.acme.com/verify?token=abc123"
    assert extract_link(text, "other.com") is None
    assert extract_link("https://x.com/page", "") is None            # no verification wording


def test_html_to_text_strips_scripts():
    assert "alert" not in html_to_text("<script>alert(1)</script><p>Code <b>123456</b></p>")


class Src:
    def __init__(self, mails): self.mails = mails
    def recent(self, since, limit=15): return [m for m in self.mails if m.ts >= since]


def _msg(uid, ts, sender, text):
    from naukri_bot.mailbox import _Msg
    return _Msg(uid, ts, sender, "OTP", text)


def test_mailbox_ignores_old_and_other_senders_and_never_reuses():
    cfg = settings.load(path="", profile="t")
    cfg["mail"].update(poll_seconds=0.05, wait_seconds=0.4)
    now = time.time()
    src = Src([_msg("old", now - 600, "info@naukri.com", "OTP 111111"),
               _msg("spam", now, "promo@shop.com", "OTP 222222"),
               _msg("good", now, "Naukri <info@naukri.com>", "Your OTP is 333333")])
    mb = Mailbox(cfg, source=src)
    assert mb.wait_for_code(now - 30, ["naukri"]) == "333333"
    assert mb.wait_for_code(now - 30, ["naukri"]) is None              # same mail is not used twice


def test_mailbox_disabled_without_config():
    cfg = settings.load(path="", profile="t")
    assert Mailbox(cfg).enabled is False
    cfg["mail"].update(imap_user="a@b.com", imap_password="x")
    assert Mailbox(cfg).describe() == "imap"
    cfg["mail"].update(gmail_refresh_token="r", gmail_client_id="c")
    assert Mailbox(cfg).describe() == "gmail_api"
    cfg["mail"]["enabled"] = False
    assert Mailbox(cfg).enabled is False


class FakeDriver:
    def __init__(self, cookies): self.cookies, self.added = cookies, []
    def get_cookies(self): return self.cookies
    def add_cookie(self, c): self.added.append(c)


def test_session_roundtrip_and_expiry(tmp_path, monkeypatch):
    cfg = settings.load(path="", profile="t")
    cfg["root"] = str(tmp_path)
    assert session.save_session(FakeDriver([{"name": "x", "value": "1", "domain": ".naukri.com"}]), cfg) is False   # not logged in
    ck = [{"name": "nauk_at", "value": "T", "domain": ".naukri.com", "path": "/", "secure": True},
          {"name": "other", "value": "o", "domain": ".google.com"}]
    assert session.save_session(FakeDriver(ck), cfg) is True
    saved = json.load(open(session.session_path(cfg)))
    assert [c["name"] for c in saved["cookies"]] == ["nauk_at"]                  # only naukri cookies
    d = FakeDriver([])
    assert session.restore_session(d, cfg) == 1 and d.added[0]["expiry"] > time.time()   # session cookie got an expiry
    saved["saved_at"] = time.time() - 40 * 86400
    json.dump(saved, open(session.session_path(cfg), "w"))
    assert session.has_saved_session(cfg) is False                               # too old
    session.clear_session(cfg)
    assert not os.path.exists(session.session_path(cfg))


def test_remember_session_can_be_turned_off(tmp_path):
    cfg = settings.load(path="", profile="t")
    cfg["root"] = str(tmp_path)
    cfg["account"]["remember_session"] = False
    assert session.save_session(FakeDriver([{"name": "nauk_at", "value": "T", "domain": ".naukri.com"}]), cfg) is False
    assert not os.path.exists(session.session_path(cfg))
