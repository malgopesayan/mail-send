"""Server timer with an authenticated GitHub Actions backup."""
import logging
import threading
import time
from contextlib import asynccontextmanager
from functools import partial

import schedule_clock
import secrets as pysecrets
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, field_validator

import config
import db
import maintenance
import pipeline
import storage
from auth import current_user

router = APIRouter()
GRACE = timedelta(minutes=config.SCHEDULE_GRACE_MIN)
MAX_SCHEDULES_PER_USER = 8


class ScheduleIn(BaseModel):
    label: str = "Run"
    run_at: str
    enabled: bool = True
    mode: Literal["search", "send", "both", "boards"] = "both"

    @field_validator("run_at")
    @classmethod
    def _check(cls, v):
        try:
            h, m = (int(x) for x in str(v).split(":")[:2])
        except ValueError:
            raise ValueError("run_at must look like HH:MM")
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError("run_at out of range")
        return f"{h:02d}:{m:02d}"


def _own(uid: str, sid: str):
    ref = db.schedules().document(sid)
    snap = ref.get()
    if not snap.exists or snap.to_dict().get("uid") != uid:
        raise HTTPException(404, "No such schedule")
    return ref


@router.get("/api/schedules")
def list_schedules(u: dict = Depends(current_user)):
    rows = [{**d.to_dict(), "id": d.id} for d in db.schedules().where("uid", "==", u["uid"]).stream()]
    rows.sort(key=lambda r: r.get("run_at", ""))
    tz = _tz(db.get_user(u["uid"])["settings"]["timezone"])
    now = datetime.now(tz)
    for row in rows:
        row["next_run_at"] = None
        if row.get("enabled"):
            due, upcoming = schedule_clock.timing(row, now, GRACE)
            row["next_run_at"] = (due or upcoming).isoformat()
            row["due"] = bool(due)
    return {"timezone": tz.key, "schedules": rows, "last_check": _last_check}


@router.post("/api/schedules")
def create_schedule(body: ScheduleIn, u: dict = Depends(current_user)):
    mine = list(db.schedules().where("uid", "==", u["uid"]).stream())
    if len(mine) >= MAX_SCHEDULES_PER_USER:
        raise HTTPException(400, f"Max {MAX_SCHEDULES_PER_USER} schedules")
    ref = db.schedules().document()
    ref.set({**body.model_dump(), "uid": u["uid"], "last_run_at": None, "created_at": db.now_iso()})
    invalidate()
    return {"id": ref.id}


@router.patch("/api/schedules/{sid}")
def update_schedule(sid: str, body: ScheduleIn, u: dict = Depends(current_user)):
    ref = _own(u["uid"], sid)
    old = ref.get().to_dict() or {}
    fields = body.model_dump()
    if any(old.get(k) != fields[k] for k in ("enabled", "mode", "run_at")):
        fields["active_from"] = db.now_iso()
    ref.update(fields)
    invalidate()
    return {"ok": True}


@router.delete("/api/schedules/{sid}")
def delete_schedule(sid: str, u: dict = Depends(current_user)):
    _own(u["uid"], sid).delete()
    invalidate()
    return {"ok": True}


@router.get("/api/healthz")
def healthz():
    return {"ok": True, "running": pipeline.any_running()}


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return ZoneInfo(config.DEFAULT_TZ)


@router.post("/api/cron/tick")
def cron_tick(x_cron_secret: str = Header(default="")):
    if not config.CRON_SECRET or not pysecrets.compare_digest(x_cron_secret, config.CRON_SECRET):
        raise HTTPException(401, "bad cron secret")
    count = check_due(force=True)
    storage.ping()
    maintenance.daily()
    return {"woken": True, "users_started": count, "running": pipeline.any_running()}


_lock = threading.Lock()
_changed = threading.Event()
_next_scan = 0.0
_last_check = None
_log = logging.getLogger("uvicorn.error")


def invalidate():
    _changed.set()


def check_due(force=False):
    global _next_scan, _last_check
    with _lock:
        # Avoid re-reading all schedules every minute when none can be due.
        if not force and not _changed.is_set() and time.time() < _next_scan:
            return 0
        _changed.clear()
        _next_scan = 0
        next_scan = time.time() + 600
        zones, due = {}, {}
        for snap in db.schedules().where("enabled", "==", True).stream():
            row = snap.to_dict()
            uid = row["uid"]
            if uid not in zones:
                zones[uid] = _tz(db.get_user(uid)["settings"]["timezone"])
            try:
                slot, upcoming = schedule_clock.timing(row, datetime.now(zones[uid]), GRACE)
                next_scan = min(next_scan, upcoming.timestamp())
                if slot:
                    due.setdefault(uid, []).append(snap)
            except (ValueError, KeyError, TypeError):
                _log.exception("Invalid daily schedule %s", snap.id)

        count = 0
        for uid, snapshots in due.items():
            try:
                requested = {step for snap in snapshots
                             for step in pipeline.MODE_STEPS[snap.to_dict().get("mode", "both")]}
                steps = [s for s in ("boards", "search", "process", "send") if s in requested]
                stamp = datetime.now(zones[uid]).isoformat()
                client = db.fs()
                if pipeline.start_user_run(
                    uid, steps, trigger="schedule", mode="schedule",
                    before_start=partial(schedule_clock.claim, client, snapshots, stamp),
                    on_finish=partial(schedule_clock.finish, client, snapshots, stamp),
                ):
                    count += 1
                else:
                    next_scan = 0  # Busy with another run. Try again next minute.
            except Exception:
                next_scan = 0
                _log.exception("Could not start scheduled run")
        _next_scan = next_scan
        _last_check = db.now_iso()
        return count


def _timer(stop):
    while not stop.is_set():
        try:
            check_due()
        except Exception:
            _log.exception("Schedule check failed. Will retry next minute.")
        stop.wait(60 - time.time() % 60)


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    invalidate()
    worker = threading.Thread(target=_timer, args=(stop,), name="schedule-clock", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=2)
