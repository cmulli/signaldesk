# SignalDesk SPY V12: Setup Guide (fresh Windows PC, new Webull account)

This package is a clean, standalone copy of the SignalDesk SPY V12 trading desk (code as of Nov 26, 2026). It has no keys, tokens, account numbers, personal details or trade history, and is not connected to anyone else's accounts. You supply your own Webull account, keys and PC. Follow the steps in order. Budget about 2 hours, plus 1–2 business days if you also need Webull's production API approval.

> **Safety first.** V12 is **paper only**. The Webull host is hard-coded to the sandbox (`api.sandbox.webull.com`), and the trader refuses to start against anything else. Nothing in this guide turns on live trading.

---

## 0. What you are building

| Piece | What it does |
|---|---|
| `SPY_V12_TRADER.py` | The trader. Streams SPY from Webull, builds 1/5/15-minute bars plus VWAP and EMAs, asks the local AI, places paper orders, and manages exits. |
| `v12_control.py` + `*.cmd` | Start, stop, restart and status. A supervisor/watchdog restarts a crashed trader up to 3 times in 30 minutes. |
| `SPY_V12_DESK.py` + `desk_v11.html` | Read-only dashboard at `http://127.0.0.1:8780`. |
| Ollama + `qwen3:4b-instruct` | Free local AI on your PC. No paid OpenAI calls (hard-disabled). |
| Webull OpenAPI (paper) | Market data (HTTP and MQTT stream) and paper orders through the official Python SDK. |
| Tailscale (optional) | Lets you view the dashboard on your phone privately. |
| Grok Bot routines (optional) | Daily start, premarket checks and 15-minute health checks. See `OPERATIONS.md`. |

---

## 1. Prerequisites

**Hardware**
- A Windows 10/11 64-bit PC that stays on during market hours (7:30 AM–4:15 PM ET). Disable sleep in Power settings.
- An NVIDIA GPU with **6 GB+ VRAM** is recommended. On a 6 GB card such as a GTX 1660 Ti the model replies in about 3–8 s. CPU-only also works but is slower. Replies over 11 s time out and are treated as "no entry / hold", so a slow CPU means fewer trades.
- 16 GB RAM and at least 10 GB free disk. Logs are capped at about 40 MB/day and kept 21 days. The trader blocks new buys when free space is low.

**Software**
1. **Python 3.14 (64-bit)**. 3.14.8 is the tested version; 3.13 also passes the test suite. Install from python.org with "Add python.exe to PATH" checked.
2. **Ollama for Windows**: https://ollama.com/download. Let it install its Startup shortcut so it runs at login.
3. **Tailscale** (optional): https://tailscale.com/download
4. **Accurate clock.** Order and quote freshness checks are measured in seconds. Run `w32tm /resync` as admin, or create a scheduled task that resyncs a few times each weekday (for example 7:20 AM, 11:30 AM and 1:30 PM ET).

---

## 2. Webull OpenAPI access (new account)

V12 uses the **official Webull OpenAPI** through `webull-openapi-python-sdk` 3.0.3. Docs: https://developer.webull.com

### 2a. Open the brokerage account
1. Open a Webull brokerage account in your own name. The Trading API is for individual account holders.
2. **V12 only trades a CASH account.** On startup, `v11_broker.py` lists your accounts and requires exactly one with `account_class = INDIVIDUAL_CASH`, `account_type = CASH`, and an account number ending in the 4 characters you configure (step 4). A margin account will not work.

### 2b. Get PAPER (sandbox) keys. This is what V12 uses.
1. Log in at webull.com, click your avatar, then **Developer Console**.
2. Top-left, click **paperTrade**, then **Confirm Switch**.
3. Go to **API Keys**, then **Apply for OpenAPI for PaperTrade**. This is auto-approved in minutes.
4. Click **Register an API Application**, give it a name, keep permissions **Market Data + Trading**, and submit.
5. Click **Generate Key**. Copy the **App Key** and **App Secret** right away. Webull shows them only once. **Reset Key** makes new keys and kills the old ones immediately.
6. In the paperTrade environment, find your paper **cash** account number and note its **last 4 characters**.

### 2c. Real-time market data (required for this strategy)
- Without a paid OpenAPI data subscription, sandbox stock and options data is **15 minutes delayed**. V12 detects that and **blocks entries** (any quote over 60 s old counts as delayed, and option quotes must report delay 0).
- Real-time data in the sandbox needs the matching **production OpenAPI** subscription on the same Webull login:
  - **Nasdaq Basic (Level 1) Non-Display, OpenAPI**: SPY quotes and stream
  - **OPRA Real-Time Non-Display, OpenAPI**: option quotes
- This means you also complete the production **Apply for API Service** step (Developer Console in normal/prod mode, **Access Credentials → API Keys**). Review takes about 1–2 business days. Then subscribe under Subscribe Advanced Quotes. **Subscriptions bought in the Webull app or desktop (QT) do NOT carry over to the API.**
- Only one device can use LV1/LV2 OpenAPI data at a time. Don't run two desks on the same login.
- You never put production keys into V12. Only the paper keys go in `.env`.

### 2d. How V12 authenticates
- `paper_credentials.py` reads `WEBULL_PAPER_APP_KEY` and `WEBULL_PAPER_APP_SECRET` from a local `.env` file in the program folder.
- `SPY_V12_TRADER.py` builds `ApiClient(key, secret, 'us')`, points it at `api.sandbox.webull.com`, and keeps the SDK's access token in a **temporary folder deleted on exit**. No token is stored on disk long-term.
- The SDK signs every request (HMAC) and connects to the MQTT stream at `data-api.sandbox.webull.com`.
- Secrets are never logged. The broker adapter only logs allow-listed error fields.

---

## 3. Folder and Python setup

```bat
:: 1. Choose <INSTALL_DIR>, e.g. C:\SignalDesk. Avoid cloud-synced folders (OneDrive/Dropbox) if possible: sync can lock files
mkdir <INSTALL_DIR>
:: 2. Unzip the package and copy its code\SignalDesk-SPY-V12 folder into <INSTALL_DIR>, so you have <INSTALL_DIR>\SignalDesk-SPY-V12\SPY_V12_TRADER.py
cd <INSTALL_DIR>\SignalDesk-SPY-V12
:: 3. Create the venv INSIDE the program folder. The launchers look for .venv here first.
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The launchers (`Start-SPY-V12.cmd` and others) also look in `..\SignalDesk-SPY-Setup\.venv`, `..\SignalDesk-SPY-V11.3\.venv` and `..\.venv`. Those are leftovers from older installs; with a local `.venv` you don't need any of them.

---

## 4. Local AI (Ollama)

```bat
ollama pull qwen3:4b-instruct
ollama list            :: must show qwen3:4b-instruct
```
- The exact model tag matters. `v12_ai_provider.LOCAL_MODEL = 'qwen3:4b-instruct'`, and `ollama_ready()` checks that tag.
- V12 talks to `http://127.0.0.1:11434` only. `Start-SPY-V12.cmd` runs `v12_ollama_warm.py` first, which starts Ollama hidden if needed (no window) and loads the model with `keep_alive 8h`. While running, the desk's Ollama guard checks it every 30 s and restarts it if it stops answering.
- Turn OFF Ollama auto-update: Ollama tray icon > Settings > uncheck "Auto-download updates". A forced auto-update can kill Ollama right before the open.

### Slow CPU-only PC: the 13-second AI timeout (built in since 2026-12-10)
Since package 2026-12-10 the desk waits up to `OLLAMA_TIMEOUT = 13.0` seconds for each local AI reply (it was 11.0). Nothing to do: it is part of the package, so do not edit it. On a CPU-only PC where `qwen3:4b-instruct` takes about 9-13 s per reply, replies that used to be skipped at 11 s are now evaluated like any other reply. The model, prompt, entry rules and exits are untouched, the desk's own 15-second limit on reply age still applies, and a reply is still rejected if the chart or price moved too far while waiting. Entries that wait 11-13 s are a few seconds later than on a fast PC. The AI model is unchanged (`qwen3:4b-instruct`): no lighter model passed the check described in the changelog, so there is no new `ollama pull` step.
If you applied the old manual 13.0 edit from the 2026-12-08 guide, the overlay simply replaces it with the same value.
- About 2.5 GB download. On a 6 GB GPU it fits fully in VRAM. Close games and other GPU apps during market hours.

---

## 5. Configure the account placeholders and keys

```bat
cd <INSTALL_DIR>\SignalDesk-SPY-V12
.venv\Scripts\python.exe configure_account.py --last4 <WEBULL_ACCOUNT_LAST4> --owner <OWNER_NAME> --tailscale-name <PC_TAILSCALE_NAME>
Save-Paper-Keys.cmd        :: paste the PAPER App Key, then App Secret (input is hidden). Writes .env
.venv\Scripts\python.exe -m unittest test_v12 test_v12_local_bridge test_v12_local_only test_v12_option_watch test_v12_ollama_guard test_v11 test_v12_fixed_flags test_v12_hni36_fixes test_v12_hni38_39 test_v12_hni43_chase15 test_v12_hni45 test_v12_bar_early_wake test_v12_early_trigger_shadow test_v12_review_shadows test_earlytrigger_shadow_summary test_chop_block_pricing test_v12_tightrange_shadow test_v12_gex_shadow test_v12_option_flow_log test_v12_wallbounce_shadow test_v12_alttrail_shadow test_v12_daytag_shadow test_v12_daytag_live test_v12_fasttag_shadow test_v12_entryq_shadow test_v12_gex_shadow test_v12_option_flow_log test_v12_wallbounce_shadow test_v12_alttrail_shadow test_v12_daytag_shadow test_v12_daytag_live
```
- The test run should end with `OK` (417 tests with 1 skipped when this package was built, Dec 10). Also run `node test_desk_ui.js` if Node is installed; it should print PASS. Fix anything that fails before going further.
- `.env` holds readable secrets. Never upload, email or commit it. `.env.example` shows the format.
### Updating an existing install (overlay) from an older package
The robocopy overlay copies new and changed files but does **not** delete files that the new package no longer ships. No file has been removed since the 2026-12-06 package, so if 2026-12-06 is already installed there is nothing to delete. If you are updating from an older package (2026-11-26b or earlier), after the overlay delete exactly these five obsolete files from `<INSTALL_DIR>\SignalDesk-SPY-V12` (they belong to features that were removed; the new code does not use them):
```bat
cd <INSTALL_DIR>\SignalDesk-SPY-V12
del v12_chop_shadow.py v12_shadow.py chop_shadow_summary.py test_v12_chop_shadow.py test_v12_shadow.py
```
Leave `webull_v12_data\` (including old `chop-shadow-*.jsonl` and `shadow-*.jsonl` logs), `.env` and `.venv` alone. Then run `configure_account.py` again (same values), run the tests above, and start.
- `config.example` lists every setting, the file it lives in, and today's value.

---

## 6. First run (outside market hours is fine)

1. **Feed check (dry run, no orders, no AI inference):**
   `Check-SPY-V12-Feed.cmd 180` connects to Webull paper data for 180 s and auto-stops. Results are in `webull_v12_data\dry-run-feed.json` and `health.json`. During feed hours (weekdays 7:00 AM–4:00 PM ET) you want the stream connected, a realtime verdict, and a last tick age of a few seconds. If you see "delayed", go back to step 2c.
2. **Start:** double-click `Start-SPY-V12.cmd`, or run it remotely with `Start-SPY-V12.cmd --no-pause`. It warms Ollama, runs the startup check, launches the supervisor in the background, and opens the desk.
3. **Status / Stop / Restart:** `Status-SPY-V12.cmd`, `Stop-SPY-V12.cmd`, `Restart-SPY-V12.cmd`. The same commands work as `python v12_control.py start|stop|restart|status [--dry-run --seconds N]`.
   - Stopping **never closes positions**. Webull keeps the broker-held −50% emergency stop working.
   - On start, V12 re-reads Webull positions and open orders and re-verifies or places each emergency stop before managing.
   - Single instance only, on ports 18782 (supervisor), 18781 (trader) and 8780 (desk).

### The paper-only safety locks (leave them alone)
| Lock | Where |
|---|---|
| Sandbox host hard-coded; any other host causes `SystemExit('Live trading is locked…')` | `v11_broker.py`, `SPY_V12_TRADER.py` (assert), `v12_stream.py` |
| Only the configured paper CASH account (last 4) can trade | `v11_broker.ACCOUNT_SUFFIX` |
| `--dry-run` refuses every order operation | `v11_broker.Gateway.execute` |
| Paid AI off | `v12_ai_provider.CLOUD_AI_ENABLED = False`, `v11_ai_limits.DAILY_DOLLARS = 0.0` |
| Desk is read-only (POST returns 405) | `SPY_V12_DESK.py` |
| 1 contract per lane; no averaging down; no opposite-side exposure | engine and AI policy |

---

## 7. The dashboard

Open `http://127.0.0.1:8780`. It shows the SPY chart, AI status and next-trigger note, lanes and positions, today's trades and P&L, health (stream, quote age, broker), and the equity history (`/history?range=1D|1W|1M|6M|1Y|YTD`). Raw state is at `/state` (desk.json) and health at `/health`.

The desk only reads data. Start and stop come from the `.cmd` launchers.

### Remote view from your phone (Tailscale)
1. Install Tailscale on the PC and your phone, and sign both into the same tailnet.
2. On the PC: `tailscale serve --bg --http 8780 http://127.0.0.1:8780`
3. On the phone, open `http://<PC_TAILSCALE_NAME>:8780`. This is tailnet-only. **Do not use `tailscale funnel`**, which would make it public.
4. `Monitor-V11.py` (via `Run-V11-Utility.ps1 -Script Monitor-V11.py`) is an optional read-only watcher for a second computer on the tailnet.

---

## 8. Scheduled startup

The recommended setup is a Grok Bot routine that runs `Start-SPY-V12.cmd --no-pause` on the PC at **7:30 AM ET** every weekday (see `OPERATIONS.md`). Either option works:
- **Grok Bot routine** (recommended): it also reports back that the desk is up. The PC must be registered with your Grok Bot as one of your computers so the bot can run commands on it.
- **Windows Task Scheduler:** create a task with trigger weekdays 7:30 AM, action `cmd.exe /c "<INSTALL_DIR>\SignalDesk-SPY-V12\Start-SPY-V12.cmd" --no-pause`, start-in set to the program folder, and "Run only when user is logged on" (Ollama runs in the user session).
- Make sure Ollama starts at login (Startup folder shortcut) and the PC doesn't sleep.

---

## 9. Verify it works before the open (premarket checklist)

Run these between 8:00 and 9:25 AM ET:
1. `Status-SPY-V12.cmd` shows the supervisor and trader running.
2. `webull_v12_data\health.json` should show:
   - `stream` connected with a **realtime** verdict and a last tick age of a few seconds
   - broker balances/positions/open orders refreshed within 30 s and no `last_error`
   - AI shows `Local AI (qwen3:4b-instruct via Ollama, free)` and the model is warm
   - open positions: none, unless you're holding overnight (V12 normally flattens by 3:45 PM ET)
3. The desk loads at `http://127.0.0.1:8780` and on your phone through Tailscale.
4. The account equity on the desk matches the Webull paper account.
5. At 9:30 the status should move from market closed, to "SPY 60-second health warmup", to watching. The first entries are possible once at least 5 completed M1 bars exist (about 9:35).

Logs to check when something is wrong: `webull_v12_data\errors.log`, `console.log`, `trader-console.log`, `supervisor-stderr.log`, `events-YYYY-MM-DD.jsonl`, `local-ai-YYYY-MM-DD.jsonl`, `shadow-YYYY-MM-DD.jsonl`.

---

## 10. Things to know
- **Market calendar:** `v11_ai_features.py` HOLIDAYS and EARLY lists cover **2026 and 2027 only**. Add 2028 dates before Jan 2028 or the desk will treat every day as non-trading.
- **Paper account reset:** if you reset the Webull paper balance, do it while V12 is stopped and flat. Restart afterwards so the start-of-day equity is re-read.
- **Changes:** only edit code while stopped and flat, back up the files first, run the tests, then restart. Code comments note why each rule exists and when it was added.
- **Legacy files:** `Install-V11.ps1/.vbs`, `SignalDesk-V11.pyw`, `Configure-AI.pyw`, `v11_ai_client.py`, `v11_ai_budget.py`, `v112_upgrade.py` and similar are from earlier versions. They're kept because V12 imports parts of them. Their OpenAI path is hard-disabled. You do not need to run the V11 installer.
