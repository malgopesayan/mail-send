"""HTTP API between the website / Render and the JobMailer Agent on the person's PC.

Two audiences, two kinds of authentication:
  * the signed-in person (Firebase ID token):   /api/naukri/agent*     pair, look at, disconnect the PC
  * the agent (long random token from pairing): /api/agent/*           poll for work, report progress, fetch codes

The agent token only works on /api/agent/*. It can read nothing but what a run needs: the bot settings (without any
Naukri password, Gmail token or IMAP password), the resume, and e-mailed verification codes while a run is active."""
import re
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import config
import db
import naukri_runner
import storage
from auth import current_user

router = APIRouter()


# ------------------------------------------------------------------------------ the person's side
@router.get("/api/naukri/agent")
def agent_status(u: dict = Depends(current_user)):
    return naukri_runner.agent_view(u["uid"])


@router.post("/api/naukri/agent/pair")
def agent_pair(request: Request, u: dict = Depends(current_user)):
    base = config.APP_BASE_URL
    if "localhost" in base or "127.0.0.1" in base:
        base = str(request.base_url).rstrip("/")
    if base.startswith("http://") and not re.match(r"http://(localhost|127\.0\.0\.1)(:|/|$)", base):
        base = "https://" + base[len("http://"):]       # hosted sites are https; a proxy may hide that from the request
    out = naukri_runner.pair(u["uid"], base)
    return {**out, "server": base}


@router.delete("/api/naukri/agent")
def agent_disconnect(u: dict = Depends(current_user)):
    naukri_runner.revoke(u["uid"])
    return naukri_runner.agent_view(u["uid"])


# -------------------------------------------------------------------------------- the agent's side
def current_agent(authorization: str = Header(default="")) -> str:
    """FastAPI dependency: the uid that this agent token belongs to."""
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing agent token")
    uid = naukri_runner.authenticate(authorization.split(" ", 1)[1])
    if not uid:
        raise HTTPException(401, "Agent token is not valid (it may have been replaced or revoked on the website)")
    return uid


class HelloIn(BaseModel):
    host: str = Field("", max_length=80)
    version: str = Field("", max_length=40)


class PollIn(HelloIn):
    busy: bool = False


class LogLine(BaseModel):
    kind: str = Field("muted", max_length=10)
    msg: str = Field("", max_length=300)


class ProgressIn(BaseModel):
    run_id: str = Field(max_length=64)
    logs: list[LogLine] = Field(default_factory=list, max_length=100)
    stage: str = Field("", max_length=40)
    counts: dict[str, int] | None = None
    login_error: str = Field("", max_length=40)


class FinishIn(BaseModel):
    run_id: str = Field(max_length=64)
    outcome: str = Field(max_length=20)
    message: str = Field("", max_length=400)
    counts: dict[str, int] | None = None
    login_error: str = Field("", max_length=40)
    summary: str = Field("", max_length=300)
    session: str = Field("", max_length=20)


class MailPeekIn(BaseModel):
    run_id: str = Field(max_length=64)
    kind: str = Field(pattern="^(code|link)$")
    since: float
    senders: list[str] = Field(default_factory=list, max_length=10)
    host_hint: str = Field("", max_length=80)
    used: list[str] = Field(default_factory=list, max_length=50)


@router.post("/api/agent/hello")
def hello(body: HelloIn, uid: str = Depends(current_agent)):
    naukri_runner._touch(uid, body.model_dump())
    return {"ok": True, "email": db.get_user(uid).get("email", ""), "server_time": time.time()}


@router.post("/api/agent/poll")
def poll(body: PollIn, uid: str = Depends(current_agent)):
    return naukri_runner.agent_poll(uid, {"host": body.host, "version": body.version}, body.busy)


@router.post("/api/agent/progress")
def progress(body: ProgressIn, uid: str = Depends(current_agent)):
    return naukri_runner.agent_progress(uid, body.run_id, [l.model_dump() for l in body.logs], body.stage,
                                        body.counts, body.login_error)


@router.post("/api/agent/finish")
def finish(body: FinishIn, uid: str = Depends(current_agent)):
    return naukri_runner.agent_finish(uid, body.run_id, body.outcome, body.message, body.counts,
                                      body.login_error, body.summary, body.session)


@router.get("/api/agent/resume")
def resume(uid: str = Depends(current_agent)):
    """The person's main resume, for the application forms. Only while a run is active."""
    if not naukri_runner.active_run_id(uid):
        raise HTTPException(403, "No active run")
    meta = db.get_user(uid).get("resume")
    if not meta or not meta.get("path"):
        raise HTTPException(404, "No resume uploaded")
    try:
        data = storage.download(config.RESUME_BUCKET, meta["path"])
    except Exception:  # noqa: BLE001
        raise HTTPException(404, "Resume file not found")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", meta.get("name") or "resume.pdf")[:80]
    return Response(data, media_type="application/octet-stream", headers={"X-Filename": name})


_MAILBOXES: dict[str, tuple] = {}


@router.post("/api/agent/mail/peek")
def mail_peek(body: MailPeekIn, uid: str = Depends(current_agent)):
    """One look at the person's mailbox for a verification code / link that arrived after `since`.
    Only while this agent has an active run. Returns just the code or link, never mail text."""
    if not naukri_runner.active_run_id(uid) or naukri_runner.active_run_id(uid) != body.run_id:
        raise HTTPException(403, "No active run")
    import gmail_service as gm
    from naukri_bot import bridge
    from naukri_bot.mailbox import Mailbox, MailError
    cached = _MAILBOXES.get(uid)
    if cached and cached[0] == body.run_id:
        box = cached[1]
    else:
        user, sec = db.get_user(uid), db.get_secrets(uid)
        box = Mailbox({"mail": {**bridge.mail_settings(user, sec, gm), "provider": "auto"}})
        _MAILBOXES[uid] = (body.run_id, box)
    if not box.enabled:
        return {"enabled": False}
    since = max(body.since, time.time() - 3600)
    try:
        hit = box.find(body.kind, since, body.senders, body.host_hint, body.used)
    except MailError as exc:
        return {"enabled": True, "error": str(exc)[:200]}
    return {"enabled": True, "value": hit[0], "uid": hit[1]} if hit else {"enabled": True}
