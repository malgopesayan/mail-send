"""Stands in for agent/worker.py in tests: speaks the same NAUKRI_EVENT protocol, drives no browser.
FAKE_MODE: complete | slow | login | challenge | crash"""
import json
import os
import sys
import time


def emit(stage, **f):
    print("NAUKRI_EVENT " + json.dumps({"stage": stage, **f}), flush=True)


cfg_path = sys.argv[1]
cfg = json.load(open(cfg_path))
os.remove(cfg_path)                                   # like the real worker
mode = os.environ.get("FAKE_MODE", "complete")
assert os.environ.get("JM_TOKEN") and os.environ.get("JM_SERVER") and os.environ.get("JM_RUN_ID")
print("worker has config for", cfg["root"] != "" and "a folder", flush=True)
emit("Preparing"); emit("Starting browser"); emit("Step", step="browser_ready"); emit("Checking login")
if mode == "login":
    emit("Session", state="needs_login"); sys.exit(3)
if mode == "challenge":
    emit("LoginDiagnostic", reason="challenge"); sys.exit(3)
if mode == "crash":
    emit("Error", error="browser_start"); sys.exit(1)
emit("Session", state="saved"); emit("Searching")
emit("Job", title="Python Developer", company="Acme", status="applied")
emit("Job", title="Intern <script>", company="X\x00Y", status="skipped", note="title has 'intern'")
emit("Counts", applied=1, skipped=1, failed=0, dry_run=0)
if mode == "slow":
    time.sleep(120)
emit("Counts", applied=2, skipped=1, failed=0, dry_run=0)
emit("Summary", text="Applied: 2 | external links saved: 0 | skipped: 1 | failed: 0")
emit("Finished")
