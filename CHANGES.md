# What changed: Naukri auto-apply now runs on your PC, controlled from the website

**Why it didn't work:** the website started a headless Chromium *inside the Render container*. A free Render instance (512 MB) can't
run Chrome reliably, and Naukri tends to block server browsers, so runs failed or showed "access denied".

**New design (your diagram):**
Website -> Render FastAPI (queue, progress, pairing) -> Firestore -> **JobMailer Agent on your Windows PC** -> Chrome -> Naukri.

## Added
* `agent/` - the Windows agent (`JobMailer Agent.exe`): polls the website, opens a visible Chrome, runs the existing bot one job at a time,
  streams progress, obeys Stop. Build with `agent/build_exe.bat`, the `build-agent` GitHub workflow, or run `agent/run_agent.bat`. See `agent/README.md`.
* `naukri_agent_api.py` - pairing endpoints + the agent's API (poll / progress / finish / resume / verification-code lookup).
* Website: **Your PC agent** panel (Connect a PC, online status, Disconnect) and Start / Dry run / Stop that queue commands.
* `tests/test_agent.py`, `tests/test_agent_worker.py`, `tests/fake_worker.py` - 40 new tests (pairing, auth, queue, stop, expiry, allowance,
  secrets never sent to the PC, Firestore-usage limits, the real agent runner against the real API).

## Changed
* `naukri_runner.py` - was a server-side browser launcher; now the run coordinator (state in Firestore + memory cache).
* `naukri_bot/bridge.py` - `build_agent_cfg()` builds the PC's config *without* the Naukri password, Gmail token or IMAP password.
* `naukri_bot/mailbox.py` - `find()`: one-shot lookup so the server can read verification codes for the agent.
* `naukri_bot/web_progress.py` - shared event -> console-line mapping; new `Job` events show "Applied: <title> @ <company>".
* `naukri_bot/naukri.py` - two extra progress events only (job result line, "log in in the Chrome window" hint). Behaviour unchanged.
* `Dockerfile`, `render.yaml` - Chromium and `NAUKRI_WEB_RUN_ENABLED` removed; uvicorn runs with `--proxy-headers`.
* `static/index.html`, `static/naukri.js` - new UI; the password popup is gone (you log in to Naukri yourself in Chrome, once).

## Removed
* The server-side Chromium run (`--web-run`, password-over-stdin, server browser profile) and its tests.

## Render settings
Set `APP_BASE_URL` to your public https address (the connection code contains it). Keep a single instance.
