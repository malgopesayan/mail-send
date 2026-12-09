"""Company-site applier: real Chrome against tests/company_site.py, AI faked. Covers the three behaviours that matter:
 1) first visit  -> page downloaded, AI plans it, plan stored in the domain DB
 2) next job, same domain -> stored playbook replayed, AI NOT called
 3) site changed -> replay fails, page re-downloaded, AI fixes the plan, DB updated
"""
import json, os, sys, threading, time
from types import SimpleNamespace
import pytest
from naukri_bot import settings as config
from naukri_bot.external import DomainDB, ExternalApplier, page_sig, detect_ats, domain_of
from naukri_bot.tests.company_site import app, STATE

PORT = 5098
BASE = f"http://127.0.0.1:{PORT}"


class FakeAI:
    enabled = True
    calls = 0

    def __init__(self):
        self.plans, self.error_prompts = 0, 0

    def chat(self, *a, **k): return "OK"

    def ask_json(self, user, system=None, **kw):
        self.calls += 1
        if "FIELDS:" not in user:                                   # Answerer
            return {"answer": "0"}
        self.plans += 1
        if "THE PREVIOUS ATTEMPT FAILED" in user:
            self.error_prompts += 1
        fields = user.split("FIELDS:\n", 1)[1].split("\n\nPAGE HTML", 1)[0]
        items = json.loads(fields)
        acts = []
        for it in items:
            lab = (it.get("label") or it.get("text") or "").lower()
            if it["tag"] == "button" and "accept" in lab:
                acts.append({"do": "click", "ref": it["ref"]}); continue
        for it in items:
            lab = (it.get("label") or it.get("text") or "").lower()
            if it["tag"] == "a" and "apply now" in lab:
                return {"page_type": "job_description", "summary": "job page", "actions": acts + [{"do": "click", "ref": it["ref"]}]}
        for it in items:
            lab, r = (it.get("label") or "").lower(), it["ref"]
            if it.get("type") == "file": acts.append({"do": "upload_resume", "ref": r})
            elif "first" in lab: acts.append({"do": "type", "ref": r, "value": {"profile": "first_name"}})
            elif "last" in lab: acts.append({"do": "type", "ref": r, "value": {"profile": "last_name"}})
            elif "email" in lab: acts.append({"do": "type", "ref": r, "value": {"profile": "email"}})
            elif "phone" in lab: acts.append({"do": "type", "ref": r, "value": {"profile": "phone"}})
            elif "kubernetes" in lab: acts.append({"do": "type", "ref": r, "value": {"ask": it["label"]}})
            elif it.get("type") == "checkbox": acts.append({"do": "check", "ref": r})
        for it in items:
            if it["tag"] == "button" and any(w in (it.get("text") or "").lower() for w in ("submit", "send")):
                acts.append({"do": "click", "ref": it["ref"]})
        return {"page_type": "application_form", "summary": "form", "actions": acts}


@pytest.fixture(scope="module")
def site():
    threading.Thread(target=lambda: app.run(port=PORT, use_reloader=False), daemon=True).start()
    time.sleep(1.2)


def test_helpers(tmp_path):
    assert domain_of("https://www.Example.com/x") == "example.com"
    assert detect_ats("boards.greenhouse.io") == "greenhouse" and detect_ats("acme.com") == "custom"
    a = page_sig("https://x.com/job/123/apply", [{"tag": "input", "name": "email"}, {"tag": "button", "text": "Submit"}])
    b = page_sig("https://x.com/job/999/apply", [{"tag": "input", "name": "email"}, {"tag": "button", "text": "Send"}])
    assert a == b                                                  # job id and button wording do not change the fingerprint
    db = DomainDB(str(tmp_path / "d.db"))
    db.touch_domain("a.com", "custom", "https://a.com")
    db.save_step("a.com", "sig", "form", "https://a.com/x/1", [{"do": "click"}], "p.html")
    assert db.get_step("a.com", "sig")["actions"] == [{"do": "click"}]
    sid = db.get_step("a.com", "sig")["id"]
    db.step_failed(sid, "boom")
    assert db.get_step("a.com", "sig")["fail_count"] == 1
    db.save_step("a.com", "sig", "form", "https://a.com/x/1", [{"do": "type"}], "p2.html")        # re-learned plan replaces it
    row = db.get_step("a.com", "sig")
    assert row["actions"] == [{"do": "type"}] and row["fail_count"] == 0
    assert db.forget("a.com") == 1 and db.get_step("a.com", "sig") is None


def test_company_site_learning(site, tmp_path):
    from naukri_bot.answers import Answerer
    from naukri_bot.browser import close_driver, create_driver
    cfg = config.load(path="")
    cfg["root"] = str(tmp_path)
    resume = tmp_path / "resume.pdf"; resume.write_text("%PDF-1.4 test")
    cfg["profile"].update(first_name="Sayan", last_name="Malgope", email="s@example.com", phone="9999999999",
                          resume_path=str(resume), total_experience_years=1.5, skill_years={"python": 1.5})
    cfg["run"].update(profile_dir=str(tmp_path / "prof"), headless=True, delay_between_actions=[0.05, 0.1])
    cfg["external"].update(enabled=True, skip_domains=[])
    ai = FakeAI()
    driver = create_driver(cfg, plain=True)
    try:
        ext = ExternalApplier(driver, cfg, ai, Answerer(cfg, ai))
        job = SimpleNamespace(title="Backend Engineer", company="Acme")

        # 1) first visit: AI plans the job page and the form
        driver.get(f"{BASE}/careers/job/1")
        r = ext.apply(job)
        assert r.status == "applied", r
        assert ai.plans == 2, ai.plans
        assert STATE["submissions"][-1]["form"]["first_name"] == "Sayan"
        assert STATE["submissions"][-1]["form"]["k8"] == "1.5" and STATE["submissions"][-1]["file"] == "resume.pdf"
        d = tmp_path / "healing" / "external" / "127.0.0.1_5098"
        assert (d / "index.html").exists(), "index.html was not downloaded"
        dom = ext.db.known_domain("127.0.0.1:5098")
        assert dom["successes"] == 1 and "application_form" in dom["flow"] and "success" in dom["flow"]
        assert len(ext.db.list_domains()) == 1 and ext.db.list_domains()[0]["playbook_steps"] == 2

        # 2) another job on the same domain: replayed from the database, no AI planning
        plans = ai.plans
        driver.get(f"{BASE}/careers/job/2")
        r = ext.apply(job)
        assert r.status == "applied", r
        assert ai.plans == plans, "stored playbook should have been replayed without the AI"
        assert len(STATE["submissions"]) == 2

        # 3) the company changes its form -> stored playbook fails -> page re-read by the AI -> DB updated
        STATE["variant"] = "v2"
        driver.get(f"{BASE}/careers/job/3")
        r = ext.apply(job)
        assert r.status == "applied", r
        assert ai.plans == plans + 1 and ai.error_prompts == 1, "AI should be asked once, with the error"
        assert ext.db.c.execute("SELECT COUNT(*) FROM errors").fetchone()[0] >= 1
        plans = ai.plans
        driver.get(f"{BASE}/careers/job/4")                          # and the corrected playbook now works by itself
        assert ext.apply(job).status == "applied"
        assert ai.plans == plans
    finally:
        close_driver(driver)


def test_naukri_button_to_company_site(site, tmp_path, monkeypatch):
    """Whole path: Naukri job with 'Apply on company site' -> new tab -> company form -> back; logged as applied."""
    from naukri_bot import naukri
    from naukri_bot.browser import close_driver, create_driver
    from naukri_bot.util import read_history
    from naukri_bot.tests import mock_site
    threading.Thread(target=lambda: mock_site.app.run(port=5097, use_reloader=False), daemon=True).start()
    time.sleep(1.2)
    NK = "http://127.0.0.1:5097"
    STATE["variant"] = "v1"
    mock_site.STATE["company_url"] = f"{BASE}/careers/job/77"
    monkeypatch.setattr(naukri, "HOME", NK + "/")
    cfg = config.load(path="")
    cfg["root"] = str(tmp_path); os.makedirs(tmp_path / "all excels")
    resume = tmp_path / "resume.pdf"; resume.write_text("%PDF-1.4 test")
    cfg["profile"].update(first_name="Sayan", last_name="Malgope", email="s@example.com", phone="9999999999", resume_path=str(resume))
    cfg["run"].update(profile_dir=str(tmp_path / "prof"), headless=True, delay_between_actions=[0.05, 0.1],
                      delay_between_jobs=[0.1, 0.2], break_every_n_jobs=[50, 60])
    cfg["external"]["skip_domains"] = []
    driver = create_driver(cfg, plain=True)
    n_before = len(STATE["submissions"])
    try:
        driver.get(NK + "/"); driver.add_cookie({"name": "nauk_at", "value": "x"})
        bot = naukri.NaukriBot(driver, cfg, FakeAI())
        jobs = bot.collect_jobs("Python Developer", "Pune", 1)
        job = next(j for j in jobs if j.id == "444444444444")
        assert bot.process_job(job) == "applied"
        assert len(driver.window_handles) == 1, "company tab must be closed again"
        assert NK in driver.current_url
    finally:
        close_driver(driver)
    assert len(STATE["submissions"]) == n_before + 1
    rows = read_history(str(tmp_path / "all excels" / "applied.csv"))
    assert rows and rows[0]["job_id"] == "444444444444" and "company site" in rows[0]["note"]

def test_social_fields_never_use_resume_summary_or_wrong_domain():
    from naukri_bot.external import link_field, candidate_link, validated_profile_link

    linkedin = {"tag": "input", "type": "text", "label": "LinkedIn"}
    assert link_field(linkedin) == "linkedin"
    assert candidate_link({"summary": "SUMMARY: Python and AI/ML developer"}, "linkedin", linkedin) is None
    assert candidate_link({"linkedin_url": "https://example.com/in/person"}, "linkedin", linkedin) is None
    assert candidate_link({"summary": "LinkedIn: https://www.linkedin.com/in/example-person"}, "linkedin", linkedin) == "https://www.linkedin.com/in/example-person"
    assert candidate_link({"summary": "https://linkedin.com/in/one https://linkedin.com/in/two"}, "linkedin", linkedin) is None
    assert validated_profile_link("https://linkedin.com.evil.example/in/person", "linkedin") is None
    assert validated_profile_link("https://linkedin.com/company/example", "linkedin") is None

    twitter = {"tag": "input", "label": "X (formerly Twitter)", "placeholder": "@"}
    assert link_field(twitter) == "twitter"
    assert candidate_link({"twitter_url": "https://x.com/example_user"}, "twitter", twitter) == "example_user"
    assert candidate_link({"summary": "Experienced Python developer"}, "twitter", twitter) is None
    assert link_field({"tag": "textarea", "label": "Professional summary"}) is None
    assert link_field({"tag": "input", "type": "url", "label": "Portfolio"}) == "website"
    assert candidate_link({"summary": "https://example.com"}, "website", {"tag": "input"}) is None
    assert candidate_link({"portfolio_url": "https://example.com/me"}, "website", {"tag": "input"}) == "https://example.com/me"

