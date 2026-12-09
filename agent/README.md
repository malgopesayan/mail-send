# JobMailer Agent (Windows PC)

The Naukri auto-apply needs a real Chrome with a real person's login. A free Render server can't provide that
(and Naukri tends to block server browsers), so the browsing happens **on your own PC**:

```
Website (Start / Stop / Dry run / Settings)
        │  HTTPS
        ▼
Render – FastAPI                     Firestore
  run queue, progress, pairing  ───►  run state, settings, results
        ▲
        │  HTTPS, every 5 s, authenticated with your connection code
        │
JobMailer Agent.exe  (your PC)  ───►  Google Chrome  ───►  Naukri
```

* The agent only makes **outgoing** connections to your own site. Nothing on your PC is exposed to the internet.
* **Start** on the website queues a run. The agent picks it up within about 5 seconds, opens Chrome, applies one job
  at a time and streams progress to the website console. **Stop** closes Chrome. **Dry run** opens matching jobs but never applies.
* A run that your PC doesn't pick up within 5 minutes is cancelled, so nothing starts "later by surprise".

## Set up (once)

1. **Get the program.** Either
   * GitHub → *Actions* → **build-agent** → *Run workflow* → download the artifact `JobMailer-Agent-windows` (contains `JobMailer Agent.exe`), or
   * on a Windows PC with Python 3.11/3.12 double-click `agent\build_exe.bat` → `agent\dist\JobMailer Agent.exe`, or
   * no build at all: double-click `agent\run_agent.bat` (runs from source; installs what it needs on first start).
2. Install **Google Chrome** on that PC if it isn't there.
3. Website → **Naukri auto-apply** → *Your PC agent* → **Connect a PC** → copy the code.
4. Start `JobMailer Agent.exe`, paste the code when asked (or run `JobMailer Agent.exe --code JM1...`). It says
   *Connected to … as you@gmail.com* and the website shows **● Online**.
5. Press **Dry run** on the website. Chrome opens on your PC; the first time, **log in to Naukri in that window**
   (you have up to 5 minutes). The login is remembered in the agent's own Chrome profile, so it's needed only once.
6. When the dry run looks right, press **Start auto-apply**.

Windows SmartScreen may warn about an unsigned program ("More info" → "Run anyway"). Building it yourself, as in step 1, avoids downloading anything from a stranger.

## Day to day

Leave the agent window open (minimize it). To start it with Windows: `"JobMailer Agent.exe" --install-startup` (undo with `--uninstall-startup`).
The agent can run on any PC where Chrome is installed, but only one PC is connected at a time: **Make a new code** on the website replaces the old one.

| Command | What it does |
|---|---|
| `JobMailer Agent.exe` | Connect (first time) and wait for work |
| `--code JM1...` | Connect with the code from the website |
| `--reset` | Forget the saved code |
| `--install-startup` / `--uninstall-startup` | Start with Windows or not |
| `--version` | Print the version |

## What is sent where

| Data | Goes to your PC? |
|---|---|
| Job keywords, locations, limits, your profile answers (CTC, notice period …), NVIDIA key for form answers | Yes, at the start of each run, over HTTPS |
| **Naukri password** | **Never.** You type it in Chrome yourself; this website doesn't store it |
| **Gmail token / IMAP password** | **Never.** When Naukri e-mails a verification code, the website looks in your mailbox and passes only the code to the agent (only during a run) |
| Resume file | Yes, during a run, to attach to applications |
| Connection code | Stored in `%LOCALAPPDATA%\JobMailerAgent\config.json` on your PC. The website keeps only a hash. **Disconnect this PC** on the website invalidates it at once |

Everything else (Chrome profile with your Naukri login, CSV history of applications, logs) stays in `%LOCALAPPDATA%\JobMailerAgent\naukri\`.

## Troubleshooting

| Website says | Do this |
|---|---|
| *Not connected* / *Offline* | Start the agent on the PC; check its window for the reason (no internet, code replaced) |
| *Your PC agent did not pick this up within 5 minutes* | The agent isn't running or can't reach the site. Start it and press Start again |
| *Login needed* | Press Start again and log in to Naukri in the Chrome window that opens |
| *Verification required* / *Access blocked* | Naukri showed a security check. Complete it in that Chrome window, or open Naukri in your usual browser to check your account. The agent never works around checks |
| *Chrome exited during startup* / *driver versions do not match* | Close other Chrome windows that use the agent profile; update Google Chrome |
| *Lost contact with your PC agent* | The PC slept or went offline during the run. Applications already submitted stay submitted |

The free Render service sleeps after about 15 minutes without requests; while the agent runs it polls every 5 seconds,
which keeps the service awake (a single always-on free service fits inside Render's 750 free hours per month).
If the site was asleep, the first connection can take up to a minute; the agent just waits and retries.
