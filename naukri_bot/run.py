"""Naukri auto applier.

Standalone:   python -m naukri_bot.run [--config user_config.json] [--profile NAME] ...
Linked:       python -m naukri_bot.run --uid <firebase uid>   (or --email you@gmail.com)   - uses your mail-send settings
Login once:   python -m naukri_bot.run --login   (visible window; afterwards headless runs need no login)
"""
import argparse
import json
import random
import sys
import time

from naukri_bot import settings, web_progress
from naukri_bot.ai import NvidiaClient
from naukri_bot.util import logger, setup_logging


def parse(argv=None):
    ap = argparse.ArgumentParser(prog="naukri_bot.run", description="Naukri auto applier")
    ap.add_argument("--config", default=settings.USER_CONFIG_PATH, help="standalone: path of user_config.json")
    ap.add_argument("--profile", default="default", help="standalone: name of your data folder (~/.naukri-bot/<name>)")
    ap.add_argument("--uid", help="linked: mail-send user id (uses that user's saved settings, NVIDIA key, Gmail)")
    ap.add_argument("--email", help="linked: the e-mail the user signs in to mail-send with")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--headless", dest="headless", action="store_true", default=None, help="no visible browser window")
    g.add_argument("--headed", dest="headless", action="store_false", help="show the browser window")
    ap.add_argument("--web-run", action="store_true", help="server run using standard headless Selenium")
    ap.add_argument("--dry-run", action="store_true", help="open jobs, never press Apply")
    ap.add_argument("--login", "--login-only", dest="login", action="store_true",
                    help="open a VISIBLE Chrome so you can log in once (session is saved), then exit")
    ap.add_argument("--logout", action="store_true", help="forget the saved login (session file + Chrome profile)")
    ap.add_argument("--status", action="store_true", help="show whether a login is saved and what is configured")
    ap.add_argument("--max", type=int, help="max applications this run")
    ap.add_argument("--heal-html", help="offline: ask the AI for selectors from a saved healing/html/*.html file")
    ap.add_argument("--element", help="with --heal-html: element name from naukri_bot/naukri.py ELEMENTS")
    ap.add_argument("--test-ai", action="store_true", help="check that the NVIDIA API key works")
    ap.add_argument("--test-mail", action="store_true", help="check that the mailbox can be read (for verification codes)")
    ap.add_argument("--domains", action="store_true", help="list the company sites learned so far")
    ap.add_argument("--forget-domain", help="delete the stored playbook of one company domain")
    ap.add_argument("--external-url", help="try the company-site applier directly on this career/apply URL")
    ap.add_argument("--title", default="the job")
    ap.add_argument("--company", default="the company")
    return ap.parse_args(argv)


def load_cfg(a):
    """-> (cfg, db_or_None, uid_or_None)"""
    if a.uid or a.email:
        import db
        from naukri_bot import bridge
        uid = bridge.find_uid(db, a.uid or a.email)
        return bridge.build_cfg(uid), db, uid
    return settings.load(a.config, profile=a.profile), None, None


def main(argv=None) -> int:
    a = parse(argv)
    if a.web_run:
        web_progress.enable()
        web_progress.emit("Preparing")
    cfg, db, uid = load_cfg(a)
    if a.headless is not None:
        cfg["run"]["headless"] = a.headless
    if a.dry_run:
        cfg["run"]["dry_run"] = True
    if a.max:
        cfg["run"]["max_applies_per_run"] = a.max
    if a.web_run:
        if not uid:
            raise ValueError("Web runs require an authenticated user")
        # Never use server-wide Naukri account credentials for another user.
        sec = db.get_secrets(uid)
        supplied = json.loads(sys.stdin.readline(4096))
        username = sec.get("naukri_username", "")
        cfg["root"] = settings.web_data_dir(uid, username)
        cfg["account"].update(username=username, password=supplied.get("password", ""), manual_login=False)
        del supplied
        cfg["run"]["profile_dir"] = ""
        cfg["mail"]["imap_password"] = sec.get("naukri_imap_password", "")
        cfg["run"].update(headless=True, use_undetected_chromedriver=False, run_non_stop=False,
                          skip_external_apply=True, stop_on_unanswered_question=True, standard_browser=True)
        cfg["external"]["enabled"] = False
        cfg["healing"]["enabled"] = False
    if a.login:
        cfg["run"]["headless"] = False        # a person has to be able to type
        cfg["run"]["login_wait_seconds"] = max(cfg["run"].get("login_wait_seconds", 300), 300)
    setup_logging(settings.path(cfg, "logs"))
    ai = NvidiaClient(cfg)

    from naukri_bot import session
    from naukri_bot.mailbox import Mailbox
    mailbox = Mailbox(cfg)

    if a.status:
        print(f"data folder : {cfg['root']}")
        print(f"saved login : {'yes' if session.has_saved_session(cfg) else 'no'}")
        print(f"headless    : {cfg['run']['headless']}")
        print(f"AI          : {'on (' + cfg['ai']['model'] + ')' if ai.enabled else 'off (no NVIDIA key)'}")
        print(f"mailbox     : {mailbox.describe()}")
        print(f"auto login  : {'yes' if cfg['account']['username'] and cfg['account']['password'] and not cfg['account']['manual_login'] else 'no (manual, once)'}")
        return 0
    if a.logout:
        session.clear_session(cfg, wipe_profile=True)
        print("Saved Naukri login removed.")
        return 0
    if a.test_ai:
        print(ai.chat("Reply with exactly: OK", max_tokens=20))
        return 0
    if a.test_mail:
        if not mailbox.enabled:
            print("Mailbox is not configured (needs the connected Gmail with read access, or IMAP user + app password).")
            return 1
        try:
            n = len(mailbox.source().recent(time.time() - 86400))
        except Exception as exc:  # noqa: BLE001
            print(f"Mailbox ({mailbox.describe()}) FAILED: {exc}")
            return 1
        print(f"Mailbox ({mailbox.describe()}) OK - {n} mail(s) in the last 24 h readable.")
        return 0
    if a.heal_html:
        from naukri_bot.naukri import ELEMENTS
        from naukri_bot.selfheal import offline_heal
        print(offline_heal(ai, cfg, ELEMENTS, a.element or "apply_button", a.heal_html))
        return 0
    if a.domains or a.forget_domain:
        import os
        from naukri_bot.external import DomainDB
        ddb = DomainDB(os.path.join(cfg["root"], cfg["external"]["db_path"]))
        if a.forget_domain:
            print(f"removed {ddb.forget(a.forget_domain.lower())} stored step(s) for {a.forget_domain}")
            return 0
        rows = ddb.list_domains()
        if not rows:
            print("no company domains learned yet")
        for r in rows:
            print(f"{r['domain']:<38} ats={r['ats']:<14} applied={r['successes']} failed={r['failures']} "
                  f"steps={r['playbook_steps']} last={r['last_status']}  flow: {r['flow'] or '-'}")
        return 0
    if not ai.enabled:
        logger.info("NOTE: AI is off (no NVIDIA key) - rule-based answers only and NO self-healing.")
    if not cfg["search"]["keywords"] and not a.login:
        logger.info("No search keywords set - add them in Settings -> Naukri (or user_config.json).")
        return 1

    from naukri_bot.browser import close_driver, create_driver
    from naukri_bot.naukri import NaukriBot, NeedLogin
    driver, code = None, 0
    try:
        logger.info("Browser: %s | saved login: %s | mailbox: %s", "headless" if cfg["run"]["headless"] else "visible window",
                    "yes" if session.has_saved_session(cfg) else "no", mailbox.describe())
        web_progress.emit("Starting browser")
        driver = create_driver(cfg)
        web_progress.emit("Step", step="browser_ready")
        if a.external_url:
            from types import SimpleNamespace
            from naukri_bot.answers import Answerer
            from naukri_bot.external import ExternalApplier
            driver.get(a.external_url)
            ext = ExternalApplier(driver, cfg, ai, Answerer(cfg, ai))
            ext.mailbox = mailbox
            res = ext.apply(SimpleNamespace(title=a.title, company=a.company))
            logger.info("RESULT: %s | %s | %s", res.status, res.domain, res.note)
            return 0
        bot = NaukriBot(driver, cfg, ai, mailbox=mailbox)
        if a.login:
            bot.ensure_login()
            logger.info("Logged in. The login is saved: later runs (also --headless) will not ask again.")
            _report(db, uid, session="saved", last_error="")
            return 0
        if a.web_run:
            web_progress.emit("Checking login")
            try:
                bot.ensure_login()
            except NeedLogin:
                _report(db, uid, session="needs_login", last_error="Naukri login required")
                return 3  # No job processing yet; the launcher may release the reservation.
            # Keep the cookie-based session, but discard the one-time password.
            cfg["account"]["password"] = ""
        web_progress.emit("Searching")
        while True:
            bot.run_once()
            logger.info("\n" + bot.summary())
            _report(db, uid, session="saved", last_run=time.strftime("%Y-%m-%d %H:%M"),
                    last_summary=bot.summary().splitlines()[0], last_error="")
            if not cfg["run"]["run_non_stop"] or bot.limit_left() <= 0:
                web_progress.emit("Counts", **{k: bot.stats[k] for k in ("applied", "skipped", "failed", "dry_run")})
                web_progress.emit("Finished")
                break
            wait = random.uniform(*map(float, cfg["run"]["repeat_wait_minutes"])) * 60
            logger.info("Next round in %d min.", wait / 60)
            time.sleep(wait)
    except NeedLogin as exc:
        logger.info("LOGIN NEEDED: %s", exc)
        _report(db, uid, session="needs_login", last_error=str(exc)[:240])
        code = 2
    except KeyboardInterrupt:
        logger.info("Stopped by user.")
    finally:
        if driver is not None:
            web_progress.emit("Step", step="closing")
        close_driver(driver)
    return code


def _report(db, uid, **fields) -> None:
    if db is not None and uid:
        from naukri_bot import bridge
        bridge.report(db, uid, **fields)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        if "--web-run" not in sys.argv:
            raise
        web_progress.enable()
        web_progress.emit("Error", error=web_progress.classify(exc))
        sys.exit(1)
