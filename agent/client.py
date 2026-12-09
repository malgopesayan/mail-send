"""HTTPS client for the web app. One method per endpoint; every failure becomes one of three exceptions."""
import requests

from agent import __version__


class Unauthorized(Exception):
    """The token was replaced or revoked on the website."""


class Conflict(Exception):
    """The server no longer considers this run current (cancelled, expired or replaced)."""


class NetworkError(Exception):
    """Could not reach the server, or it answered with a 5xx (Render free may still be waking up)."""


class ServerClient:
    def __init__(self, server: str, token: str, host: str = "", session=None):
        self.server = server.rstrip("/")
        self.host = host
        self.s = session or requests.Session()
        self.h = {"Authorization": f"Bearer {token}"}

    def _call(self, method: str, path: str, body: dict | None = None, timeout=(10, 75), raw=False):
        try:
            kwargs = {"headers": self.h, "timeout": timeout}
            if body is not None:
                kwargs["json"] = body
            r = self.s.request(method, self.server + path, **kwargs)
        except requests.RequestException as exc:
            raise NetworkError(type(exc).__name__) from None
        if r.status_code == 401:
            raise Unauthorized()
        if r.status_code == 409:
            raise Conflict()
        if r.status_code >= 500 or r.status_code in (408, 429):
            raise NetworkError(f"HTTP {r.status_code}")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", "")
            except Exception:  # noqa: BLE001
                detail = ""
            raise NetworkError(f"HTTP {r.status_code} {detail if isinstance(detail, str) else ''}".strip())
        return r if raw else r.json()

    def _info(self) -> dict:
        return {"host": self.host, "version": __version__}

    def hello(self) -> dict:
        return self._call("POST", "/api/agent/hello", self._info())

    def poll(self, busy: bool = False) -> dict:
        return self._call("POST", "/api/agent/poll", {**self._info(), "busy": busy})

    def progress(self, run_id: str, logs: list, stage: str, counts: dict | None, login_error: str) -> dict:
        return self._call("POST", "/api/agent/progress", {"run_id": run_id, "logs": logs, "stage": stage or "",
                                                          "counts": counts or None, "login_error": login_error or ""})

    def finish(self, run_id: str, outcome: str, message: str, counts: dict | None, login_error: str,
               summary: str, session: str) -> dict:
        return self._call("POST", "/api/agent/finish", {"run_id": run_id, "outcome": outcome, "message": message[:400],
                                                        "counts": counts or None, "login_error": login_error or "",
                                                        "summary": summary[:300], "session": session or ""})

    def resume(self) -> bytes:
        return self._call("GET", "/api/agent/resume", raw=True).content

    def mail_peek(self, run_id: str, kind: str, since: float, senders, host_hint: str, used) -> dict:
        return self._call("POST", "/api/agent/mail/peek", {"run_id": run_id, "kind": kind, "since": since,
                                                           "senders": list(senders or [])[:10], "host_hint": host_hint or "",
                                                           "used": list(used)[-50:]})
