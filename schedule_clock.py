"""Daily schedule timing and Firestore claims shared by the web timer and cron."""
from datetime import datetime, timedelta


def timing(row, now, grace):
    """Return (due slot or None, next daily slot), in the user's timezone."""
    h, m = map(int, row["run_at"].split(":")[:2])
    today = now.replace(hour=h, minute=m, second=0, microsecond=0)
    slot = today if now >= today else today - timedelta(days=1)
    upcoming = slot + timedelta(days=1)
    last = row.get("last_run_at")
    if last and datetime.fromisoformat(last).timestamp() >= slot.timestamp():
        return None, upcoming
    since = row.get("active_from") or row.get("created_at")
    if since and datetime.fromisoformat(since).timestamp() >= slot.timestamp() + 60:
        return None, upcoming
    if now.timestamp() - slot.timestamp() > grace.total_seconds():
        return None, upcoming
    return slot, upcoming


def claim(client, snapshots, stamp):
    # A concurrent edit, delete or another server winning the race cancels the whole batch.
    batch = client.batch()
    for snap in snapshots:
        option = client.write_option(last_update_time=snap.update_time)
        batch.update(snap.reference, {"last_run_at": stamp, "last_status": "running"}, option=option)
    batch.commit()


def finish(client, snapshots, stamp, status):
    for snap in snapshots:
        current = snap.reference.get()
        if current.exists and current.to_dict().get("last_run_at") == stamp:
            current.reference.update({"last_status": status},
                                     option=client.write_option(last_update_time=current.update_time))
