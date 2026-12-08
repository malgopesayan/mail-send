"""Logging, pacing and CSV history helpers."""
import csv
import logging
import os
import random
import re
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler

logger = logging.getLogger("naukri_bot")


def setup_logging(log_dir: str) -> logging.Logger:
    os.makedirs(log_dir, exist_ok=True)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in logger.handlers[:]:
        logger.removeHandler(h)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows consoles
    except Exception:
        pass
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
    logger.addHandler(sh)
    fh = RotatingFileHandler(os.path.join(log_dir, "log.txt"), maxBytes=3_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S"))
    logger.addHandler(fh)
    return logger


def rand_between(rng, lo_hi=None) -> float:
    lo, hi = rng
    return random.uniform(float(lo), float(hi))


def human_sleep(rng) -> None:
    """Sleep a random time in `rng` (seconds). Occasionally a bit longer, like a distracted person."""
    t = rand_between(rng)
    if random.random() < 0.08:
        t += random.uniform(1.0, 3.0)
    time.sleep(t)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def job_id_from_url(url: str) -> str:
    m = re.search(r"-(\d{6,})(?:\?|$|#)", url or "")
    if m:
        return m.group(1)
    m = re.search(r"(\d{9,})", url or "")
    return m.group(1) if m else (url or "")


HISTORY_FIELDS = ["time", "job_id", "title", "company", "location", "experience", "status", "note", "url"]


def append_history(path: str, row: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    row = {k: row.get(k, "") for k in HISTORY_FIELDS}
    row["time"] = row["time"] or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def read_history(path: str) -> list[dict]:
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def applied_today(path: str) -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    return sum(1 for r in read_history(path) if (r.get("time") or "").startswith(today) and r.get("status") == "applied")
