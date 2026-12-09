"""Where the agent keeps its files, and the one-time connection code from the website."""
import base64
import json
import os
import re
import sys

APP = "JobMailerAgent"


def data_home() -> str:
    """JOBMAILER_AGENT_HOME, else %LOCALAPPDATA%\\JobMailerAgent (Windows) or ~/.jobmailer-agent."""
    override = os.environ.get("JOBMAILER_AGENT_HOME")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, APP)
    return os.path.join(os.path.expanduser("~"), ".jobmailer-agent")


def config_path(home: str | None = None) -> str:
    return os.path.join(home or data_home(), "config.json")


def decode_code(code: str) -> tuple[str, str]:
    """'JM1.<base64url json>' -> (server url, token). Raises ValueError with a message fit to show."""
    code = re.sub(r"\s+", "", code or "")
    if not code.startswith("JM1."):
        raise ValueError("That is not a connection code. Copy it again from the website (it starts with JM1.).")
    raw = code[4:]
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode())
        server, token = str(data["u"]).rstrip("/"), str(data["t"])
    except Exception:  # noqa: BLE001
        raise ValueError("The connection code is damaged. Copy it again from the website.")
    if not (server.startswith("https://") or server.startswith("http://localhost") or server.startswith("http://127.0.0.1")):
        raise ValueError("The connection code points to an address that is not https.")
    return server, token


def load(home: str | None = None) -> dict | None:
    try:
        with open(config_path(home), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if data.get("server") and data.get("token") else None
    except (OSError, ValueError):
        return None


def save(server: str, token: str, home: str | None = None) -> None:
    home = home or data_home()
    os.makedirs(home, exist_ok=True)
    path = config_path(home)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"server": server, "token": token}, f)


def forget(home: str | None = None) -> None:
    try:
        os.remove(config_path(home))
    except OSError:
        pass


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))
