"""JobMailer Agent - command line entry.

    JobMailer Agent.exe                 first run asks for the connection code from the website, then waits for work
    JobMailer Agent.exe --code JM1...   connect without the prompt
    JobMailer Agent.exe --install-startup / --uninstall-startup     start with Windows (or not)
    JobMailer Agent.exe --reset         forget the connection code
    JobMailer Agent.exe --worker FILE   internal: the browser worker (started by the agent itself)
"""
import argparse
import os
import platform
import socket
import sys
import time

from agent import __version__

POLL_SECONDS = 5


def _echo(text: str = "") -> None:
    try:
        print(f"{time.strftime('%H:%M:%S')}  {text}" if text else "", flush=True)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode(), flush=True)


def _startup_file() -> str:
    folder = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
    return os.path.join(folder, "JobMailer Agent.cmd")


def install_startup() -> int:
    from agent import store
    if os.name != "nt":
        _echo("Start-with-Windows is only available on Windows.")
        return 1
    if store.frozen():
        command = f'start "" /min "{sys.executable}"'
    else:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        command = f'cd /d "{root}" && start "" /min "{sys.executable}" -m agent'
    path = _startup_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("@echo off\r\n" + command + "\r\n")
    _echo(f"The agent will now start when you sign in to Windows. ({path})")
    return 0


def uninstall_startup() -> int:
    try:
        os.remove(_startup_file())
        _echo("The agent will no longer start with Windows.")
    except OSError:
        _echo("It was not set to start with Windows.")
    return 0


def _ask_code() -> str:
    _echo("Open the website -> Naukri auto-apply -> Your PC agent -> Connect a PC, copy the connection code and paste it here.")
    try:
        return input("Connection code: ").strip()
    except EOFError:
        return ""


def _connect(code: str | None):
    """-> ServerClient, after the connection check. Exits the program with a clear message on failure."""
    from agent import store
    from agent.client import NetworkError, ServerClient, Unauthorized
    cfg = store.load()
    if code:
        try:
            server, token = store.decode_code(code)
        except ValueError as exc:
            _echo(str(exc))
            return None
        cfg = {"server": server, "token": token}
        fresh = True
    elif cfg:
        fresh = False
    else:
        try:
            server, token = store.decode_code(_ask_code())
        except ValueError as exc:
            _echo(str(exc))
            return None
        cfg = {"server": server, "token": token}
        fresh = True
    client = ServerClient(cfg["server"], cfg["token"], host=socket.gethostname()[:60])
    while True:
        try:
            info = client.hello()
            break
        except Unauthorized:
            _echo("The website rejected this connection code (it was replaced or disconnected). Use --reset and connect again.")
            return None
        except NetworkError as exc:
            if fresh:
                _echo(f"Could not reach {cfg['server']} ({exc}). If the site was asleep, wait a minute and try again.")
                return None
            _echo(f"Cannot reach the website yet ({exc}). Retrying...")
            time.sleep(10)
    if fresh:
        store.save(cfg["server"], cfg["token"])
    _echo(f"Connected to {cfg['server']} as {info.get('email') or 'your account'}.")
    return client


def serve(code: str | None) -> int:
    from agent import store
    from agent.client import NetworkError, Unauthorized
    from agent.runner import run_job
    from agent import updater
    from naukri_bot.browser import chrome_major

    _echo(f"JobMailer Agent {__version__}  |  {platform.system()} {platform.release()}")
    client = _connect(code)
    if client is None:
        return 2
    if chrome_major() is None:
        _echo("WARNING: Google Chrome was not found on this PC. Install it from https://www.google.com/chrome/ - runs will fail without it.")
    home = store.data_home()
    _echo(f"Waiting for work from the website. Press Start there; leave this window open (minimize it). Files: {home}")
    delay, was_offline = POLL_SECONDS, False
    next_update = 0.0
    while True:
        try:
            if time.monotonic() >= next_update:
                next_update = time.monotonic() + updater.CHECK_SECONDS
                if updater.check(_echo):
                    return 0
            resp = client.poll(busy=False)
            if was_offline:
                _echo("Connection to the website restored.")
                was_offline = False
            delay = POLL_SECONDS
            run = resp.get("run")
            if run:
                _echo(("Scheduled profile maintenance" if run.get("maintenance") else "Dry run" if run.get("dry_run") else f"Application run (up to {run.get('limit')} applications)")
                      + " received. Opening Chrome...")
                run_job(client, run, home, echo=_echo)
                _echo("Waiting for work from the website.")
                continue
        except Unauthorized:
            _echo("The website no longer accepts this connection code. Connect the PC again from the website, then run the agent with --reset.")
            return 2
        except NetworkError as exc:
            if not was_offline:
                _echo(f"Cannot reach the website ({exc}). Will keep trying.")
            was_offline = True
            delay = min(delay * 2, 60)
        except KeyboardInterrupt:
            raise
        time.sleep(delay)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--worker"]:                      # internal: must stay free of any prompt or output
        from agent.worker import main as worker_main
        return worker_main(argv[1])
    ap = argparse.ArgumentParser(prog="JobMailer Agent", description="Runs Naukri auto-apply on this PC when you press Start on the website.")
    ap.add_argument("--code", help="connection code from the website (JM1...)")
    ap.add_argument("--reset", action="store_true", help="forget the saved connection code")
    ap.add_argument("--install-startup", action="store_true", help="start the agent when you sign in to Windows")
    ap.add_argument("--uninstall-startup", action="store_true")
    ap.add_argument("--version", action="store_true")
    a = ap.parse_args(argv)
    if a.version:
        print(__version__)
        return 0
    if a.install_startup:
        return install_startup()
    if a.uninstall_startup:
        return uninstall_startup()
    if a.reset:
        from agent import store
        store.forget()
        _echo("Connection code removed.")
        if not a.code:
            return 0
    try:
        return serve(a.code)
    except KeyboardInterrupt:
        _echo("Agent closed.")
        return 0


def entry() -> None:
    """Console entry for the packaged .exe: keeps the window open after an error so the message can be read."""
    try:
        code = main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:  # noqa: BLE001
        _echo(f"The agent stopped: {type(exc).__name__}: {exc}")
        code = 1
    if code and "--worker" not in sys.argv:
        try:
            input("Press Enter to close this window...")
        except EOFError:
            pass
    sys.exit(code)
