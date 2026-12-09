# Naukri auto-apply (part of Job Mailer)

Applies to matching Naukri jobs from **your own Chrome**, answers the recruiter questions (rules first, NVIDIA for the rest),
follows "Apply on company site" jobs and logs everything to CSV. The LinkedIn mailer in the parent folder is **not touched**.

## What is new in this version
| | |
|---|---|
| **Log in once** | After the first login the Naukri cookies are kept in the Chrome profile **and** in `<data dir>/session.json` (owner-only file). Later runs - visible or headless - do not ask again. If Naukri drops the session the bot logs in again by itself (when a password is saved) or tells you to run `--login`. |
| **Headless mode** | `--headless` (or *Headless* in Settings -> Naukri): no browser window. Same profile + saved login, normal user-agent (no "HeadlessChrome"), no-sandbox when run as root. A first login needs a window: run `--login` once, or save username + password. |
| **Verification codes from your mail** | If Naukri (or a company site) asks for an e-mailed OTP / "confirm your e-mail" link, the bot waits for the mail, types the number (or opens the https link on the same site) and continues. Only mail that arrived *after* the request counts; a mail is never used twice; mail text is never sent to the AI. |
| **Same NVIDIA key + Gmail as mail-send** | Linked mode (`--uid` / `--email`) reads your NVIDIA key/model, name/phone/resume and the Gmail connection from mail-send. Nothing is typed twice. |
| **Per-user data** | Everything lives in `~/.naukri-bot/<uid or profile>/` (Chrome profile, session, CSVs, healing files, logs). Set `NAUKRI_BOT_HOME` to move it. |

## Where does it run?
**Normally: through the JobMailer Agent** (folder `agent/`, see `agent/README.md`). The web app (Render) cannot run Chrome, and Naukri tends to
block server browsers. The agent is a small program on your Windows PC: you press **Start / Dry run / Stop** on the website, the agent opens
Chrome on your PC and runs this bot, and the progress appears in the website console. The agent needs no Firebase credentials: it gets the
bot settings from the web app over HTTPS, and e-mailed verification codes are looked up by the web app (the Gmail token never leaves it).

**Alternative: the command line**, on a computer with Google Chrome that has this project's `.env` (Firebase + `ENCRYPTION_KEY`):

```
pip install -r naukri_bot/requirements.txt
python -m naukri_bot.run --email you@gmail.com --login      # ONCE: a Chrome window opens, log in to Naukri
python -m naukri_bot.run --email you@gmail.com --dry-run    # try: opens jobs, never presses Apply
python -m naukri_bot.run --email you@gmail.com              # real run (add --headless for no window)
```
(`--email` is the Google account you sign in to the web app with; `--uid <firebase uid>` works too.)

### Reading verification codes
1. Connect Gmail in the web app (already needed for sending).
2. Settings -> Naukri -> **Allow reading verification codes**. Google shows an extra *read-only* permission; sending is unaffected.
   (`gmail.readonly` is a restricted scope: while your Google OAuth app is in *Testing* it works for your listed test users.)
3. `python -m naukri_bot.run --uid <uid> --test-mail` checks it.

The code goes to the e-mail registered on Naukri - it must be the Gmail you connected. Codes sent by SMS cannot be read (the bot stops, or with a
visible window lets you type it). Standalone alternative: `mail.provider = "imap"` + an app password (see `user_config.example.json`).

### Standalone (without mail-send)
Copy `user_config.example.json` to `user_config.json`, then `python -m naukri_bot.run --login`, `--dry-run`, run. Data folder: `~/.naukri-bot/default`.
Other commands: `--status`, `--logout` (forget the saved login), `--test-ai`, `--test-mail`, `--domains`, `--forget-domain`, `--heal-html`, `--external-url`.

### Security notes
* `session.json` = login cookies = the power of your password for naukri.com. It stays on that computer (mode 600), is never uploaded, and `--logout` deletes it.
* The Naukri password (if you save one) is stored **encrypted** (`ENCRYPTION_KEY`) with your other secrets and never sent back to the browser. You can skip it and log in by hand once.
* Never put real keys/passwords in git: `user_config.json` is git-ignored.

## Apply on the company site

When a Naukri job says **Apply on company site** (or the Apply button sends you to another website) the bot follows it in a new tab and applies there:
1. every page is downloaded: `healing/external/<domain>/index.html` (latest) + timestamped copies,
2. the page HTML + a numbered list of its fields/buttons go to the NVIDIA model, which says what to do next (click Apply, fill the form,
   upload the resume, tick the consent box, press Submit...). Personal values are never invented - they come from your profile
   (`{"profile": "email"}`) or from the same Answerer used for Naukri questions,
3. what worked is stored per domain in `healing/domains.db` (SQLite: `domains`, `steps`, `visits`, `errors`). Next job on the same
   domain replays the stored steps **without calling the AI**,
4. if the site changed or a stored step errors, the page is downloaded again, the NVIDIA model reads it together with the error and
   writes a corrected plan, which replaces the old one. A plan is only stored after it really moved the page forward.

What it will NOT do (it saves the link + reason in `external_links.csv` instead): solve CAPTCHAs, log in with Google/LinkedIn,
or create accounts (`external.create_accounts` is off by default; if you turn it on, set `external.account_password` to a NEW password,
never your Naukri one). Settings: `external` block in `config.py`.

Commands: `python -m naukri_bot.run --domains` (what was learned), `python -m naukri_bot.run --forget-domain acme.com` (drop a stored playbook),
`python -m naukri_bot.run --external-url "<career url>" --title "AI Engineer" --company "Acme"` (try one company page directly).

## Self-healing
When an element isn't found (Naukri changed a class/id) or an application stops moving:
1. the whole page is saved to `healing/html/<time>_<name>.html` (+ `.png`),
2. a cleaned copy goes to `nvidia/nemotron-3-ultra-550b-a55b`,
3. it proposes CSS selectors / next safe actions; each selector is **verified on the live page** before use,
4. working fixes are cached in `healing/learned_selectors.json` and tried first next time.
Safety: the AI may only click/type to continue the application; logout/delete/pay/upgrade/download actions are refused.
Limits per run are in `healing` in `config.py`.

## "Not detected" - what is and isn't done
Done: real Chrome (visible or headless), undetected-chromedriver, persistent profile (same device every day), no scripted login by default,
mouse glides + key-by-key typing + gradual scrolling, random delays, longer breaks every 5-9 jobs, opens jobs by clicking
them in a new tab like a person, caps (20/run, 40/day). **No tool can promise it is undetectable** - keep the caps low,
don't run 24/7, and use it only on your own account. Automation may be against Naukri's terms; that risk is yours.

## Tuning
`user_config.json` overrides defaults in `config.py` (every option is documented there):
`search.skip_title_words`, `search.max_required_min_experience`, `run.max_applies_per_day`, `profile.extra_facts`
(put facts here that the AI may use for odd questions). Questions the bot could not answer are listed at the end of a run.

## Tests
`pip install -r naukri_bot/requirements-dev.txt && pytest naukri_bot/tests` runs unit tests and an end-to-end run in real Chrome against a local fake Naukri.
