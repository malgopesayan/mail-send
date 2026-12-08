"""Tests that drive a real Chrome are skipped (not failed) when Selenium cannot start one here,
e.g. chromedriver/Chrome version mismatch on a machine without internet for selenium-manager."""
import pytest

_BROWSER_TESTS = ("test_flow", "test_external", "test_login")
_ok = {}


def _chrome_works() -> bool:
    if "v" not in _ok:
        try:
            from naukri_bot import settings
            from naukri_bot.browser import close_driver, create_driver
            import tempfile
            cfg = settings.load(path="", profile="probe")
            cfg["run"].update(headless=True, profile_dir=tempfile.mkdtemp())
            d = create_driver(cfg, plain=True)
            close_driver(d)
            _ok["v"] = (True, "")
        except Exception as exc:  # noqa: BLE001
            _ok["v"] = (False, str(exc).splitlines()[0][:150])
    return _ok["v"][0]


@pytest.fixture(autouse=True)
def _need_chrome(request):
    if any(request.node.module.__name__.endswith(n) for n in _BROWSER_TESTS) and not _chrome_works():
        pytest.skip("Chrome/chromedriver cannot start here: " + _ok["v"][1])
