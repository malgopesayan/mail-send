"""The browser worker. Runs as a child process of the agent so that Stop can kill Chrome with it.

Reads the bot config from a file the agent wrote (deleted immediately), and the server address + token from the
environment (never from the command line). Reports through `NAUKRI_EVENT` lines on stdout, which the agent turns
into website console lines. Exit codes: 0 finished, 3 login needed before any job, 2 session lost during the run,
1 error."""
import copy
import json
import os
import sys

from naukri_bot import settings, web_progress


def _load_cfg(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        given = json.load(f)
    try:
        os.remove(path)                    # holds the AI key: do not leave it on disk
    except OSError:
        pass
    cfg = copy.deepcopy(settings.DEFAULTS)
    settings._merge(cfg, given)
    cfg["root"] = given["root"]
    return cfg


def _mailbox(cfg: dict):
    m = cfg.get("mail") or {}
    if m.get("provider") == "remote":
        from agent.client import ServerClient
        from agent.remote_mail import RemoteMailbox
        client = ServerClient(os.environ["JM_SERVER"], os.environ["JM_TOKEN"])
        return RemoteMailbox(client, os.environ.get("JM_RUN_ID", ""), enabled=bool(m.get("enabled")))
    from naukri_bot.mailbox import Mailbox
    return Mailbox(cfg)


def run(cfg: dict) -> int:
    from naukri_bot import session
    from naukri_bot.ai import NvidiaClient
    from naukri_bot.browser import close_driver, create_driver
    from naukri_bot.naukri import NaukriBot, NeedLogin
    from naukri_bot.util import logger, setup_logging

    setup_logging(settings.path(cfg, "logs"))
    ai = NvidiaClient(cfg)
    mailbox = _mailbox(cfg)
    maintenance = cfg["run"].get("maintenance") or {}
    if not maintenance and not cfg["search"]["keywords"]:
        logger.info("No search keywords set - add them on the website (Naukri auto-apply).")
        return 1
    driver, code = None, 0
    try:
        logger.info("Chrome: %s | saved Naukri login: %s | mailbox: %s",
                    "hidden" if cfg["run"]["headless"] else "visible window",
                    "yes" if session.has_saved_session(cfg) else "no", mailbox.describe())
        web_progress.emit("Starting browser")
        try:
            driver = create_driver(cfg)
        except Exception as exc:  # noqa: BLE001
            if not cfg["run"].get("use_undetected_chromedriver", True):
                raise
            logger.info("Chrome driver start failed (%s). Trying the standard driver.", str(exc)[:120])
            cfg["run"]["use_undetected_chromedriver"] = False
            driver = create_driver(cfg)
        web_progress.emit("Step", step="browser_ready")
        bot = NaukriBot(driver, cfg, ai, mailbox=mailbox)
        web_progress.emit("Checking login")
        try:
            bot.ensure_login()
        except NeedLogin:
            web_progress.emit("Session", state="needs_login")
            return 3
        web_progress.emit("Session", state="saved")
        if maintenance:
            from naukri_bot import maintenance as profile_maintenance
            return profile_maintenance.run(driver, cfg, maintenance)
        preflight = cfg["run"].get("preflight_maintenance") or {}
        if preflight and not cfg["run"].get("dry_run"):
            from naukri_bot import maintenance as profile_maintenance
            web_progress.emit("Step", step="maintenance_preflight")
            result = profile_maintenance.run(driver, cfg, preflight, preflight=True)
            if result:
                web_progress.emit("Step", step="maintenance_preflight_failed")
                web_progress.emit("Finished")
                return result
            web_progress.emit("Step", step="maintenance_preflight_done")
        web_progress.emit("Searching")
        bot.run_once()
        summary = bot.summary()
        logger.info("\n" + summary)
        web_progress.emit("Counts", **{k: bot.stats[k] for k in ("applied", "skipped", "failed", "dry_run")})
        web_progress.emit("Summary", text=summary.splitlines()[0] if summary else "")
        web_progress.emit("Finished")
    except NeedLogin as exc:
        logger.info("LOGIN NEEDED: %s", exc)
        web_progress.emit("Session", state="needs_login")
        code = 2
    except KeyboardInterrupt:
        logger.info("Stopped.")
    finally:
        if driver is not None:
            web_progress.emit("Step", step="closing")
        close_driver(driver)
    return code


def main(cfg_path: str) -> int:
    web_progress.enable()
    web_progress.emit("Preparing")
    try:
        cfg = _load_cfg(cfg_path)
        return run(cfg)
    except Exception as exc:  # noqa: BLE001
        web_progress.emit("Error", error=web_progress.classify(exc))
        try:
            from naukri_bot.util import logger
            logger.info("Worker error: %s: %s", type(exc).__name__, str(exc)[:300])
        except Exception:  # noqa: BLE001
            print(f"Worker error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
        return 1
