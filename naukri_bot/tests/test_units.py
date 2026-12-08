import os, sys
from naukri_bot import settings as config
from naukri_bot.ai import extract_json
from naukri_bot.answers import Answerer, match_option, pick_notice_option
from naukri_bot.naukri import build_search_url, min_required_experience
from naukri_bot.selfheal import trim_html
from naukri_bot.util import job_id_from_url


class NoAI: enabled = False


def cfg_for_tests():
    """Self-contained: the tests must not depend on anybody's personal user_config.json."""
    cfg = config.load(path="")
    cfg["profile"].update(current_ctc_lpa=3.6, expected_ctc_lpa=7, total_experience_years=1.5, notice_period_days=30,
                          current_city="Pune", preferred_locations=["Pune"], skill_years={"python": 1.5}, skills=["Python"],
                          willing_to_relocate="Yes")
    return cfg


def A():
    return Answerer(cfg_for_tests(), NoAI())


def test_extract_json():
    assert extract_json('<think>x</think>```json\n{"a": [1,2]}\n```') == {"a": [1, 2]}
    assert extract_json('Sure! {"index": 2} done') == {"index": 2}
    assert extract_json("nothing") is None


def test_rules():
    a = A()
    assert a.by_rules("What is your current CTC in lakhs?", None) == "3.6"
    assert a.by_rules("Expected CTC (INR)", None) == "700000"
    assert a.by_rules("Total years of experience", None) == "1.5"
    assert a.by_rules("Years of experience in Python", None) == "1.5"
    assert a.by_rules("Years of experience in Kubernetes", None) is None
    assert a.by_rules("Notice period?", ["Immediate", "15 Days or less", "1 Month", "2 Months"]) == "1 Month"
    assert a.by_rules("Are you willing to relocate?", ["Yes", "No"]) == "Yes"
    assert a.by_rules("Current location", ["Mumbai", "Pune"]) == "Pune"


def test_options():
    assert pick_notice_option(60, ["Immediate", "1 Month", "2 Months", "More than 3 Months"]) == 2
    assert match_option("yes", ["No", "Yes, I am"]) == 1


def test_url():
    cfg = cfg_for_tests()
    u = build_search_url("Python Developer", "Pune", 2, cfg)
    assert u.startswith("https://www.naukri.com/python-developer-jobs-in-pune-2?k=Python+Developer&l=Pune")
    assert "experience=" in u and "jobAge=7" in u
    assert "wfhType=2" in build_search_url("AI Engineer", "Remote", 1, cfg)
    assert job_id_from_url("https://www.naukri.com/job-listings-python-dev-acme-pune-1-to-3-years-211125012345?src=x") == "211125012345"
    assert min_required_experience("3-5 Yrs") == 3 and min_required_experience("") is None


def test_trim():
    html = "<html><head><script>x</script></head><body><div class='a' style='x' onclick='bad()'><svg></svg><button id='b'>Go</button></div></body></html>"
    out = trim_html(html)
    assert "script" not in out and "svg" not in out and "onclick" not in out and "id=\"b\"" in out
