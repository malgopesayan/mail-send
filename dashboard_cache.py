"""Bounded, process-local cache for dashboard reads only. Never used to authorize sends."""
from collections import OrderedDict
from threading import Lock
from time import monotonic

_LIMIT = 600
_TTL = 3600
_users = OrderedDict()
_guard = Lock()
_loaders = [Lock() for _ in range(32)]


def changed(uid, ids):
    with _guard:
        entry = _users.get(uid)
        if entry is not None:
            entry["dirty"].update(ids)
            if len(entry["dirty"]) >= _LIMIT:
                _users.pop(uid)


def forget(uid):
    with _guard:
        _users.pop(uid, None)


def _row(doc):
    return {**doc.to_dict(), "id": doc.id}


def read(uid, page, fetch):
    # Serialize overlapping requests for the same account. Writes never wait on I/O.
    with _loaders[hash(uid) % len(_loaders)]:
        with _guard:
            entry = _users.get(uid)
            if entry is None or monotonic() >= entry["expires"]:
                entry = dict(rows=None, dirty=set(), expires=monotonic() + _TTL)
                _users[uid] = entry
            _users.move_to_end(uid)
            while len(_users) > 8:
                _users.popitem(last=False)
            previous = entry["rows"]
            dirty = entry["dirty"]
            entry["dirty"] = set()
        try:
            if previous is None:
                rows = [_row(doc) for doc in page(None, _LIMIT)]
            elif dirty:
                by_id = {r["id"]: r for r in previous if r["id"] not in dirty}
                ids = list(dirty)
                for i in range(0, len(ids), 100):
                    for doc in fetch(ids[i:i+100]):
                        if doc.exists:
                            row = _row(doc)
                            if "created_at" in row:
                                by_id[doc.id] = row
                # Firestore breaks ties on document name in the same direction.
                if len(previous) == _LIMIT:
                    boundary = previous[-1]
                    cutoff = (boundary["created_at"], boundary["id"])
                    by_id = {k: r for k, r in by_id.items() if (r["created_at"], k) >= cutoff}
                rows = sorted(by_id.values(), key=lambda r: (r["created_at"], r["id"]),
                              reverse=True)[:_LIMIT]
                if len(previous) == _LIMIT and len(rows) < _LIMIT:
                    # Fill gaps after deletions using the old page boundary.
                    rows.extend(_row(doc) for doc in page(previous[-1], _LIMIT-len(rows)))
            else:
                rows = previous
        except Exception:
            with _guard:
                entry["dirty"].update(dirty)
            raise
        with _guard:
            entry["rows"] = rows
        return rows
