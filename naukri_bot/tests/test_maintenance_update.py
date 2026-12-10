from datetime import datetime
from naukri_bot.contact import is_phone_field, phone_value
from naukri_bot.maintenance_schedule import due_tasks, supports_preflight
from agent.updater import valid_manifest, version_tuple


def test_phone_fields():
    assert is_phone_field({"tag": "input", "name": "mobileNo"})
    assert is_phone_field({"tag": "input", "name": "mobileno"})
    assert is_phone_field({"tag": "input", "type": "tel"})
    assert not is_phone_field({"tag": "input", "type": "tel", "label": "Country code"})
    assert not is_phone_field({"tag": "input", "label": "Alternative phone"})
    assert phone_value("+91 9876543210", {"maxlength": 10}) == "9876543210"
    assert phone_value("+91 9876543210") == "+919876543210"
    assert phone_value("SUMMARY: developer") is None


def test_schedule():
    cfg = {"refresh_resume_daily": True, "resave_preferences_twice_daily": True}
    now = datetime(2026, 12, 10, 9)
    assert due_tasks(now, cfg, {}, True) == {"resume": "2026-12-10", "preferences": "2026-12-10-am"}
    state = due_tasks(now, cfg, {}, True)
    assert due_tasks(now, cfg, state, True) == {}
    assert due_tasks(now.replace(hour=18), cfg, state, True) == {"preferences": "2026-12-10-pm"}
    assert due_tasks(now.replace(hour=8), cfg, {}, True) == {}
    assert due_tasks(now, {**cfg, "dry_run": True}, {}, True) == {}
    assert due_tasks(now, {}, {}, True) == {}
    assert "resume" not in due_tasks(now, cfg, {}, False)


def test_update_manifest():
    assert version_tuple("1.1.12") > version_tuple("1.1.2")
    assert valid_manifest({"version": "1.1.3", "sha256": "a" * 64, "size": 2000})
    assert not valid_manifest({"version": "bad", "sha256": "a" * 64, "size": 2000})
    assert not valid_manifest({"version": "1.1.3", "sha256": "bad", "size": 2000})
    assert not valid_manifest({"version": "1.1.3", "sha256": "a" * 64, "size": 0})


def test_preflight_compatibility():
    assert supports_preflight("1.2.1")
    assert not supports_preflight("1.1.999")
    assert not supports_preflight(None)
    cfg = {"refresh_resume_daily": True, "resave_preferences_twice_daily": True}
    assert list(due_tasks(datetime(2026, 12, 10, 10), cfg, {}, True)) == ["resume", "preferences"]
