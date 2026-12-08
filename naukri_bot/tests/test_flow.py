"""End-to-end: real Chrome + the bot's code against tests/mock_site.py. The AI is faked (no network needed)."""
import os, sys, threading, time, json, shutil, tempfile
import pytest
from naukri_bot import settings as config
from naukri_bot.tests.mock_site import app, STATE


class FakeAI:
    enabled = True
    calls = 0
    def __init__(self): self.prompts = []
    def chat(self, *a, **k): return "OK"
    def ask_json(self, user, system=None, **kw):
        self.calls += 1
        self.prompts.append(user)
        if "Element needed:" in user:                       # selector healing
            assert "data-action" in user                   # the saved/cleaned HTML really reached the model
            return {"selectors": ["button[data-action='apply-now']", "button.nonexistent"], "reason": "renamed"}
        if "QUESTION:" in user and "Kubernetes" in user:
            return {"answer": "0"}
        return {"answer": "n/a"}


@pytest.fixture(scope="module")
def server():
    t = threading.Thread(target=lambda: app.run(port=5099, use_reloader=False), daemon=True)
    t.start(); time.sleep(1.2)
    yield "http://127.0.0.1:5099"


def test_full_flow(server, tmp_path, monkeypatch):
    from naukri_bot import naukri
    from naukri_bot.browser import create_driver, close_driver
    monkeypatch.setattr(naukri, "HOME", server + "/")
    cfg = config.load(path="")
    cfg["root"] = str(tmp_path); os.makedirs(tmp_path / "all excels")
    cfg["run"].update(profile_dir=str(tmp_path / "prof"), headless=True, delay_between_actions=[0.05, 0.1],
                      delay_between_jobs=[0.1, 0.2], break_every_n_jobs=[50, 60], max_applies_per_run=10, login_wait_seconds=5)
    cfg["search"].update(keywords=["Python Developer"], locations=["Pune"], max_pages_per_search=1)
    cfg["healing"]["dir"] = "healing"
    ai = FakeAI()
    driver = create_driver(cfg, plain=True)
    try:
        driver.get(server + "/"); driver.add_cookie({"name": "nauk_at", "value": "x"})
        bot = naukri.NaukriBot(driver, cfg, ai)
        bot.run_once()
    finally:
        close_driver(driver)
    print(bot.summary())
    applied = sorted(STATE["applied"])
    assert "111111111111" in applied, "direct apply failed"
    assert "222222222222" in applied, "chat questionnaire apply failed"
    assert "555555555555" in applied, "self-healed apply failed"
    assert "333333333333" not in applied, "6-9 yrs job should be skipped"
    assert "444444444444" not in applied
    ans = " | ".join(STATE["answers"])
    assert "notice period? => 1 Month" in ans and "expected CTC in lakhs? => 7" in ans
    assert "Kubernetes? => 0" in ans and "from office? => Yes" in ans
    assert os.path.exists(tmp_path / "healing" / "learned_selectors.json")
    learned = json.load(open(tmp_path / "healing" / "learned_selectors.json"))
    assert learned["apply_button"][0] == "button[data-action='apply-now']"
    htmls = os.listdir(tmp_path / "healing" / "html")
    assert any(h.endswith(".html") for h in htmls), "page html was not saved for healing"
    ext = open(tmp_path / "all excels" / "external_links.csv").read()
    assert "444444444444" in ext
