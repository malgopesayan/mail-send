"""Mailbox stand-in for the bot: asks the web app for e-mailed verification codes.

The Gmail token / IMAP password stay on the server. The agent only ever receives the code or link itself."""
import time

from naukri_bot.util import logger


class RemoteMailbox:
    def __init__(self, client, run_id: str, enabled: bool = True, poll_seconds: float = 5.0, wait_seconds: float = 120.0):
        self.client, self.run_id = client, run_id
        self.enabled = bool(enabled)
        self.poll, self.wait = poll_seconds, wait_seconds
        self.used: list[str] = []
        self.error = ""

    def describe(self) -> str:
        return "via the web app" if self.enabled else "off"

    def _wait(self, kind: str, since: float, senders, host_hint: str, timeout, what: str):
        if not self.enabled:
            return None
        end = time.time() + float(timeout or self.wait)
        logger.info("  waiting up to %ds for the %s in your mailbox (%s)...", float(timeout or self.wait), what, self.describe())
        while True:
            try:
                resp = self.client.mail_peek(self.run_id, kind, since, senders, host_hint, self.used)
            except Exception as exc:  # noqa: BLE001  (network hiccup: try again until the deadline)
                self.error = type(exc).__name__
                resp = {}
            if resp.get("enabled") is False:
                self.error = "mailbox not available (Gmail read access or IMAP not set up on the website)"
                return None
            if resp.get("error"):
                self.error = resp["error"]
                logger.info("  mailbox: %s", self.error)
                return None
            if resp.get("value"):
                self.used.append(resp.get("uid", ""))
                logger.info("  found the %s in your mailbox", what)
                return resp["value"]
            if time.time() >= end:
                logger.info("  no %s arrived within %ds", what, float(timeout or self.wait))
                return None
            time.sleep(self.poll)

    def wait_for_code(self, since: float, senders=None, timeout=None):
        return self._wait("code", since, senders, "", timeout, "verification code")

    def wait_for_link(self, since: float, host_hint: str = "", senders=None, timeout=None):
        return self._wait("link", since, senders, host_hint, timeout, "verification link")
