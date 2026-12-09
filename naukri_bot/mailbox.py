"""Read verification codes / confirmation links from the person's mailbox so a login or sign-up can continue.

Two providers (cfg["mail"]["provider"]):
  gmail_api  the Gmail account already connected in mail-send. Needs the READ permission (a second, optional
             consent: Settings -> Naukri -> "Allow reading verification codes"). Plain sending access is NOT enough.
  imap       any mailbox: IMAP host + user + app password (works without mail-send).
  auto       gmail_api if a token with read access is available, else imap if configured, else off.

Safety rules (mail text is untrusted input):
  * only mail that arrived AFTER the bot asked for the code is considered (`since`), and one mail is never used twice;
  * only a bare number (4-8 digits) or one https link on the expected site is ever taken from a mail. The mail text is
    never sent to an AI model and never executed;
  * nothing is stored: the mailbox is only read while a code is awaited.
"""
import base64
import email
import imaplib
import re
import time
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urlparse

from naukri_bot.util import logger


class MailError(Exception):
    pass


KEYWORD_CODE_RE = re.compile(
    r"(?:otp|one[- ]time (?:password|code|pin)|verification code|security code|confirmation code|passcode|code|pin)"
    r"[^0-9]{0,45}?(?<!\d)(\d{4,8})(?!\d)", re.I)
BARE_CODE_RE = re.compile(r"(?<![\d.,/-])(\d{6})(?![\d.,/-])")
LINK_RE = re.compile(r"https://[^\s<>\"')\]]+", re.I)
LINK_WORDS = re.compile(r"verif|confirm|activate|validate|magic|token|auth|signin|login", re.I)
BAD_LINK_WORDS = re.compile(r"unsubscribe|optout|opt-out|privacy|terms|facebook|twitter|linkedin\.com/company|instagram|play\.google|apps\.apple", re.I)


def html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html or "")
    html = re.sub(r"(?s)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    return re.sub(r"[ \t\r\f\v]+", " ", unescape(text))


def extract_code(text: str) -> str | None:
    """The most likely verification code in `text`, or None. A year (19xx/20xx) next to no keyword is not a code."""
    text = (text or "")[:6000]
    m = KEYWORD_CODE_RE.search(text)
    if m:
        return m.group(1)
    for m in BARE_CODE_RE.finditer(text):
        return m.group(1)
    return None


def extract_link(text: str, host_hint: str = "") -> str | None:
    """First https link that looks like a verification link. If `host_hint` is given the link host must belong to it."""
    host_hint = (host_hint or "").lower().lstrip(".")
    for raw in LINK_RE.findall(text or ""):
        url = raw.rstrip(".,;")
        host = (urlparse(url).hostname or "").lower()
        if not host or BAD_LINK_WORDS.search(url) or not LINK_WORDS.search(url):
            continue
        if host_hint and not (host == host_hint or host.endswith("." + host_hint)):
            continue
        return url
    return None


class _Msg:
    __slots__ = ("uid", "ts", "sender", "subject", "text")

    def __init__(self, uid, ts, sender, subject, text):
        self.uid, self.ts, self.sender, self.subject, self.text = uid, ts, sender, subject, text


# --------------------------------------------------------------------------------------------- providers
class GmailApiSource:
    """Reads the latest mails through the Gmail API (read-only scope)."""

    def __init__(self, m: dict):
        client_id, secret, refresh = m.get("gmail_client_id"), m.get("gmail_client_secret"), m.get("gmail_refresh_token")
        if not (client_id and secret and refresh):
            raise MailError("Gmail is not connected with read access")
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        creds = Credentials(token=None, refresh_token=refresh, token_uri="https://oauth2.googleapis.com/token",
                            client_id=client_id, client_secret=secret)
        try:
            creds.refresh(Request())
        except Exception as exc:  # noqa: BLE001
            raise MailError(f"Gmail authorisation expired or was revoked ({str(exc)[:120]})")
        self.service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    def recent(self, since: float, limit: int = 15) -> list[_Msg]:
        from googleapiclient.errors import HttpError
        try:
            lst = self.service.users().messages().list(
                userId="me", q="newer_than:1d in:anywhere -in:sent", maxResults=limit).execute()
            out = []
            for ref in lst.get("messages", []):
                msg = self.service.users().messages().get(userId="me", id=ref["id"], format="full").execute()
                ts = int(msg.get("internalDate", "0")) / 1000.0
                if ts < since:
                    continue
                headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
                out.append(_Msg(ref["id"], ts, headers.get("from", ""), headers.get("subject", ""),
                                self._body(msg.get("payload", {}))))
            return out
        except HttpError as exc:
            if getattr(exc, "status_code", None) == 403 or " 403 " in str(exc):
                raise MailError("Gmail is connected for sending only. Allow reading verification codes in Settings -> Naukri.")
            raise MailError(f"Gmail read failed: {str(exc)[:140]}")

    @classmethod
    def _body(cls, part: dict) -> str:
        texts, htmls = [], []

        def walk(p):
            data = (p.get("body") or {}).get("data")
            mime = p.get("mimeType", "")
            if data:
                try:
                    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    raw = ""
                if mime == "text/html":
                    htmls.append(raw)
                elif mime == "text/plain":
                    texts.append(raw)
            for sub in p.get("parts", []) or []:
                walk(sub)
        walk(part)
        return "\n".join(texts) if texts else html_to_text("\n".join(htmls))


class ImapSource:
    def __init__(self, m: dict):
        if not (m.get("imap_user") and m.get("imap_password")):
            raise MailError("IMAP user / app password not set")
        self.m = m

    def recent(self, since: float, limit: int = 15) -> list[_Msg]:
        try:
            box = imaplib.IMAP4_SSL(self.m.get("imap_host") or "imap.gmail.com", timeout=30)
            box.login(self.m["imap_user"], self.m["imap_password"])
        except Exception as exc:  # noqa: BLE001
            raise MailError(f"IMAP login failed: {str(exc)[:120]}")
        out = []
        try:
            box.select("INBOX", readonly=True)
            day = datetime.fromtimestamp(since - 86400, timezone.utc).strftime("%d-%b-%Y")
            typ, data = box.search(None, "SINCE", day)
            ids = (data[0].split() if typ == "OK" and data and data[0] else [])[-limit:]
            for i in reversed(ids):
                typ, parts = box.fetch(i, "(RFC822)")
                if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                    continue
                msg = email.message_from_bytes(parts[0][1])
                try:
                    ts = parsedate_to_datetime(msg.get("Date")).timestamp()
                except Exception:  # noqa: BLE001
                    continue
                if ts < since:
                    continue
                out.append(_Msg(msg.get("Message-ID") or i.decode(), ts, str(make_header(decode_header(msg.get("From", "")))),
                                str(make_header(decode_header(msg.get("Subject", "")))), self._body(msg)))
        finally:
            try:
                box.logout()
            except Exception:  # noqa: BLE001
                pass
        return out

    @staticmethod
    def _body(msg) -> str:
        texts, htmls = [], []
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype not in ("text/plain", "text/html") or part.get_filename():
                continue
            try:
                payload = part.get_payload(decode=True) or b""
                s = payload.decode(part.get_content_charset() or "utf-8", "replace")
            except Exception:  # noqa: BLE001
                continue
            (texts if ctype == "text/plain" else htmls).append(s)
        return "\n".join(texts) if texts else html_to_text("\n".join(htmls))


# ------------------------------------------------------------------------------------------------ facade
class Mailbox:
    """`wait_for_code()` / `wait_for_link()` poll the mailbox until a matching NEW mail shows up."""

    def __init__(self, cfg: dict, source=None):
        self.m = cfg.get("mail", {})
        self.used: set[str] = set()
        self._source = source
        self.error = ""
        self.enabled = bool(source) or self._configured()

    def _provider(self) -> str:
        p = (self.m.get("provider") or "auto").lower()
        if p == "auto":
            if self.m.get("gmail_refresh_token") and self.m.get("gmail_client_id"):
                return "gmail_api"
            if self.m.get("imap_user") and self.m.get("imap_password"):
                return "imap"
            return "off"
        return p

    def _configured(self) -> bool:
        return bool(self.m.get("enabled", True)) and self._provider() in ("gmail_api", "imap")

    def source(self):
        if self._source is None:
            self._source = GmailApiSource(self.m) if self._provider() == "gmail_api" else ImapSource(self.m)
        return self._source

    def describe(self) -> str:
        return self._provider() if self.enabled else "off"

    def _scan(self, pick, since: float, senders, used: set):
        """One look at the mailbox. Returns (value, message uid) of the newest matching mail, or None.
        Raises MailError when the mailbox cannot be read."""
        senders = [s.lower() for s in (senders or []) if s]
        msgs = self.source().recent(since - 5)
        for msg in sorted(msgs, key=lambda x: -x.ts):
            if msg.uid in used:
                continue
            if senders and not any(s in msg.sender.lower() for s in senders):
                continue
            got = pick(msg)
            if got:
                return got, msg.uid
        return None

    def find(self, kind: str, since: float, senders=None, host_hint: str = "", used=()):
        """Single, non-blocking lookup used by the web app on behalf of the PC agent.
        kind = "code" | "link". Returns (value, uid) or None. Raises MailError."""
        if kind == "code":
            pick = lambda m: extract_code(m.subject + "\n" + m.text)  # noqa: E731
        elif kind == "link":
            pick = lambda m: extract_link(m.text, host_hint)  # noqa: E731
        else:
            raise MailError("unknown kind")
        return self._scan(pick, since, senders, set(used))

    def _wait(self, pick, since: float, senders, timeout, what: str):
        if not self.enabled:
            return None
        timeout = float(timeout or self.m.get("wait_seconds", 120))
        poll = float(self.m.get("poll_seconds", 5))
        end = time.time() + timeout
        logger.info("  waiting up to %ds for the %s in your mailbox (%s)...", timeout, what, self.describe())
        while True:
            try:
                hit = self._scan(pick, since, senders, self.used)
            except MailError as exc:
                self.error = str(exc)
                logger.info("  mailbox: %s", exc)
                return None
            if hit:
                got, uid = hit
                self.used.add(uid)
                logger.info("  found the %s in your mailbox", what)
                return got
            if time.time() >= end:
                logger.info("  no %s arrived within %ds", what, timeout)
                return None
            time.sleep(poll)

    def wait_for_code(self, since: float, senders=None, timeout=None) -> str | None:
        return self._wait(lambda m: extract_code(m.subject + "\n" + m.text), since, senders, timeout, "verification code")

    def wait_for_link(self, since: float, host_hint: str = "", senders=None, timeout=None) -> str | None:
        return self._wait(lambda m: extract_link(m.text, host_hint), since, senders, timeout, "verification link")
