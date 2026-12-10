"""Fixed, non-sensitive worker events for the web runner."""
import json

_enabled = False


def enable():
    global _enabled
    _enabled = True


def emit(stage, **fields):
    if _enabled:
        print("NAUKRI_EVENT " + json.dumps({"stage": stage, **fields}), flush=True)


def classify(exc, details=""):
    message = (str(exc) + " " + details).lower()
    if "sandbox" in message or "operation not permitted" in message or "failed to move to new namespace" in message:
        return "sandbox"
    if "out of memory" in message or "cannot allocate memory" in message:
        return "memory"
    if "only supports chrome version" in message or "version mismatch" in message:
        return "driver_version"
    if "cannot find chrome binary" in message or "no such driver" in message:
        return "driver_missing"
    if "chrome instance exited" in message or "devtoolsactiveport" in message or "session not created" in message:
        return "browser_start"
    if "err_name_not_resolved" in message:
        return "dns"
    if "err_connection_timed_out" in message or "err_timed_out" in message:
        return "connection_timeout"
    if "err_connection_refused" in message or "err_connection_reset" in message:
        return "connection_refused"
    if "timeout" in message or type(exc).__name__ == "TimeoutException":
        return "timeout"
    if "err_" in message or "connection" in message or "network" in message:
        return "network"
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return "dependency"
    return "unexpected"


# ------------------------------------------------------------------------------------------------
# Turning worker events into the lines the website console shows. Used by the PC agent (agent/runner.py).
# Only fixed texts are produced here, plus the job title / company that the person's own Naukri search returned.
STAGES = {
    "Preparing": "Loading your account and job settings.",
    "Starting browser": "Opening Chrome on your PC.",
    "Checking login": "Checking the Naukri login in this Chrome profile.",
    "Searching": "Searching and processing matching jobs.",
    "Finished": "Run finished.",
}

ERRORS = {
    "sandbox": "Chrome could not start its sandbox on this PC.",
    "memory": "Chrome ran out of memory. Close other programs and try again.",
    "driver_version": "Chrome and its driver versions do not match. Update Google Chrome and try again.",
    "driver_missing": "Google Chrome was not found on this PC. Install Google Chrome and try again.",
    "browser_start": "Chrome exited during startup. Close any Chrome window that uses the agent profile, then try again.",
    "timeout": "A browser operation timed out.",
    "dns": "This PC could not resolve the website hostname. Check your internet connection.",
    "connection_timeout": "The connection to the website timed out.",
    "connection_refused": "The connection was refused or reset.",
    "network": "A network or browser connection failed.",
    "dependency": "A Python dependency of the agent could not be imported. Reinstall the agent.",
    "unexpected": "The agent worker hit an unexpected error. See the agent window on your PC for details.",
}

STEPS = {
    "browser_ready": ("success", "Chrome started."),
    "home_open": ("head", "Opening Naukri homepage."),
    "home_ready": ("success", "Naukri homepage loaded."),
    "navigation_retry": ("warn", "Page did not become interactive in time. Retrying navigation once."),
    "navigation_timeout": ("fail", "Page did not become interactive after the retry. Check your internet connection."),
    "session_check": ("muted", "Checking whether Chrome is logged in to Naukri."),
    "session_restore": ("muted", "Attempting to restore the saved session."),
    "session_expired": ("warn", "Saved session is no longer valid."),
    "login_manual": ("warn", "Not logged in. Log in to Naukri in the Chrome window on your PC (needed only once). Waiting up to 5 minutes."),
    "login_open": ("head", "Opening Naukri login page."),
    "login_ready": ("success", "Naukri login page loaded."),
    "login_fields": ("muted", "Locating login form fields."),
    "login_form_wait": ("muted", "Waiting up to 45 seconds for the login form to render."),
    "login_form_ready": ("success", "Visible username and password fields found on Naukri."),
    "login_fields_missing": ("warn", "Could not find both login form fields."),
    "login_submit": ("muted", "Submitting login form."),
    "login_wait": ("muted", "Waiting for Naukri login response (up to 60 seconds)."),
    "login_rejected": ("fail", "Naukri rejected the login or reported an account problem."),
    "verification": ("warn", "Naukri requested verification."),
    "verification_failed": ("warn", "Verification could not be completed; manual action may be required."),
    "verification_done": ("success", "Verification step completed."),
    "login_success": ("success", "Logged in to Naukri."),
    "login_needed": ("warn", "Login could not be completed."),
    "session_saved": ("success", "Naukri login saved on your PC. You will not be asked again."),
    "search_page": ("head", "Opening a job search results page."),
    "search_loaded": ("success", "Search results page loaded."),
    "job_open": ("muted", "Opening and evaluating a matching job."),
    "job_applied": ("success", "Application reported successful."),
    "job_skipped": ("muted", "Job skipped by eligibility or search filters."),
    "job_dry_run": ("success", "Dry run: matching job found; no application submitted."),
    "job_failed": ("fail", "Job processing failed."),
    "job_external": ("muted", "External application link recorded."),
    "job_other": ("warn", "Job processing finished without a confirmed application."),
    "limit": ("warn", "Application limit reached."),
    "maintenance_preflight": ("head", "Checking pending profile maintenance before job search."),
    "maintenance_preflight_done": ("success", "Pending profile maintenance finished. Starting job search."),
    "maintenance_preflight_failed": ("warn", "Profile maintenance not confirmed. Job applications were not started."),
    "maintenance_resume": ("head", "Refreshing résumé from the saved frontend file."),
    "maintenance_resume_done": ("success", "Naukri confirmed résumé upload."),
    "maintenance_resume_failed": ("warn", "Résumé upload not confirmed; check Naukri manually."),
    "maintenance_preferences": ("head", "Opening existing job preferences without changing values."),
    "maintenance_preferences_done": ("success", "Preference save dialog closed without a detected error."),
    "maintenance_preferences_failed": ("warn", "Preference save not confirmed; check manually."),
    "closing": ("muted", "Closing Chrome."),
}

LOGIN_ERRORS = {
    "access_denied": "Naukri returned an access-denied or blocked page. Open Naukri in your own browser to check your account.",
    "challenge": "Naukri needs a human security check. Complete it in the Chrome window on your PC; the agent does not bypass it.",
    "unexpected_origin": "The browser was redirected away from the expected Naukri HTTPS origin. No credentials were entered.",
    "browser_error": "Browser could not inspect the login page or received a network error page.",
    "missing_both": "Neither visible login field was found after waiting 45 seconds. No credentials were entered.",
    "missing_username": "The password field exists, but the username field was not found. No credentials were entered.",
    "missing_password": "The username field exists, but the password field was not found. No credentials were entered.",
    "rejected": "Naukri reported a credential or account problem after login submission.",
    "verification_failed": "Naukri requires verification that the current login flow could not complete.",
    "response_timeout": "The login form was submitted, but login could not be confirmed before the timeout.",
}

_JOB_KIND = {"applied": "success", "dry_run": "success", "external": "muted", "skipped": "muted", "failed": "fail"}
_COUNT_KEYS = ("applied", "skipped", "failed", "dry_run")


def _clip(value, size: int) -> str:
    text = "".join(ch for ch in str(value or "") if ch.isprintable())
    return text.strip()[:size]


def describe(event: dict) -> dict:
    """Map one worker event to what the agent should record. Returns a dict with any of:
    stage, logs [(kind, msg)], counts, login_error, error, summary, session, finished.
    Unknown or malformed events produce {} - they are never shown or forwarded."""
    out: dict = {}
    if not isinstance(event, dict):
        return out
    stage = event.get("stage")
    if stage in STAGES:
        out["stage"] = stage
        out["logs"] = [("head", STAGES[stage])]
        if stage == "Finished":
            out["finished"] = True
    elif stage == "Step" and event.get("step") in STEPS:
        out["logs"] = [STEPS[event["step"]]]
    elif stage == "LoginDiagnostic" and event.get("reason") in LOGIN_ERRORS:
        out["login_error"] = event["reason"]
        out["logs"] = [("warn", LOGIN_ERRORS[event["reason"]])]
    elif stage == "PageCount":
        try:
            count = max(0, min(10000, int(event.get("count", 0))))
        except (TypeError, ValueError):
            return out
        out["logs"] = [("muted", f"Found {count} job cards on this page.")]
    elif stage == "Counts":
        try:
            out["counts"] = {k: max(0, min(100000, int(event.get(k, 0)))) for k in _COUNT_KEYS}
        except (TypeError, ValueError):
            return out
    elif stage == "Error" and event.get("error") in ERRORS:
        out["error"] = event["error"]
        out["logs"] = [("fail", ERRORS[event["error"]])]
    elif stage == "Job":
        status = event.get("status")
        title, company = _clip(event.get("title"), 90), _clip(event.get("company"), 70)
        if status in _JOB_KIND and title:
            label = {"applied": "Applied", "dry_run": "Dry run match", "external": "Company-site link saved",
                     "skipped": "Skipped", "failed": "Not applied"}[status]
            note = _clip(event.get("note"), 90) if status in ("skipped", "failed") else ""
            line = f"{label}: {title}" + (f" @ {company}" if company else "") + (f" ({note})" if note else "")
            out["logs"] = [(_JOB_KIND[status], line)]
    elif stage == "Summary":
        out["summary"] = _clip(event.get("text"), 300)
    elif stage == "Session":
        if event.get("state") in ("saved", "needs_login"):
            out["session"] = event["state"]
    return out
