# SignalDesk V12 Template Changelog

## 2026-12-10 (code snapshot as of the evening of Thursday Dec 10, 2026)

Updates since the 2026-12-08 template. Still locked: every on/off setting is fixed in the code. Install it as-is.

1. **Local AI timeout is now 13.0 s (was 11.0 s).** `v12_local_ai.OLLAMA_TIMEOUT`. A CPU-only PC running `qwen3:4b-instruct` was measured at 9.0-11.0 s per reply with 52 of 64 calls timing out at 11 s in one session, so most replies were being thrown away. The engine still discards any reply older than 15 s after capture and the worker deadline is 16 s, so 13 s is the largest value that leaves a margin. Nothing else about the AI path changed.
2. **AI model: UNCHANGED (`qwen3:4b-instruct`).** No lighter model passed the check, so the model is NOT changed and there is no new `ollama pull` step. Tested on a CPU-only copy of the desk's own prompt (package prompt format, JSON schema, same options): `qwen3:1.7b` was about 2.4x faster than `qwen3:4b-instruct` but answered ENTER_CALL at confidence 85 on every setup, including all 8 put setups it was given, so it was rejected; `qwen2.5:3b-instruct` was about 1.6x faster but chose the wrong side on 2 of 5 put setups, so it was rejected; `qwen3:4b-instruct` followed the setup side every time. Only a model that is faster, always valid and agrees with the setup side would ship.
3. **New log-only shadows (never place, cancel or block anything; all `LIVE_REACHABLE = False`, switches `SHADOW_FASTTAG_ENABLED` / `SHADOW_ENTRYQ_ENABLED` fixed on)**
   - **Fast day tag** (`fasttag-shadow-`, `v12_fasttag_shadow.py`): 5-minute expected-move pace re-checks from 09:45 plus the premarket gap, compared with the live EM tag.
   - **Entry-quality shadows** (`v12_entryq_shadow.py`): `chopreversal-`, `qualitybar-`, `reentry-` and `quoteage-shadow-YYYY-MM-DD.jsonl`.
   - `python review_shadows_summary.py [YYYY-MM-DD]` now also scores fasttag, chopreversal, qualitybar and reentry, prints fast-tag timing and the buy quote-age summary; `chopreversal_pricing.py` prices chop-reversal rows.
4. **Tests.** New `test_v12_fasttag_shadow` and `test_v12_entryq_shadow`, both added to the install test list in SETUP_GUIDE.md section 5 (417 tests, 1 skipped, ends OK on Windows).
5. **Not changed:** every live rule (profit lock 40/35, 20/15 trail, structure stop, chop and counter-trend filters, EM day tag, chase filter), paper-only locks, cloud AI hard-off. Nothing was removed, so there are no files to delete after the overlay.

## 2026-12-08 (code snapshot as of the evening of Tuesday Dec 8, 2026)

Updates since the 2026-12-06 template. Still locked: every on/off setting is fixed in the code. Install it as-is. Nothing was removed since 2026-12-06 (no files to delete after the overlay if you are on 2026-12-06).

1. **Profit lock is now 40/35 (live).** It still arms once the option's bid is 40% above the entry, and now sells after **35%** of the peak gain is given back (was 50%). Example: entry $2.00, peak $3.00, sells at $2.65 (was $2.50). Changed in `v12_local_rules.PROFIT_LOCK_GIVEBACK`; the dashboard Rules card now reads the 40/35 numbers from the desk's config instead of showing fixed text.
2. **Expected-move (EM) day tag is now live.** The Chop / Normal / Trend tag scales to the day's expected move instead of the fixed 0.6% / 1.0% limits. EM = the 0DTE at-the-money straddle mid (median of 09:31-09:34 ET quotes) as a percent of the 09:30 open, read from the desk's own option-flow log. At 10:00-10:29 the day is Chop if the 09:30-09:59 range is under 1.0 x EM; from 10:30 it is Chop if the 09:30-10:29 range is under 0.8 x EM; a Chop day becomes Trend at a session range of 1.6 x EM (or the existing VWAP-hold upgrade). Before 10:00 it is still Pending. If EM cannot be computed (no quotes), the old 0.6% / 1.0% rule is used and a `fallback_0.6pct` note is logged. The chop-day break-and-hold filter itself is unchanged. The OLD rule keeps running next to it as a log-only shadow (`oldtag-shadow-YYYY-MM-DD.jsonl`, scored by `review_shadows_summary.py`). Setting: `DAYTAG_EM_LIVE = True` (fixed, like every other setting in this package), knobs `DAYTAG_EM_A = 1.0`, `DAYTAG_EM_B = 0.8`, `DAYTAG_EM_U = 1.6`.
3. **Dashboard.** The Rules card shows the real profit-lock numbers; the AI card says "Blocked by chop filter" when the chop filter refused an entry; a day-tag pill shows the Chop / Normal / Trend tag and, when EM is in use, the EM figure.
4. **Option flow log (log only).** New `v12_option_flow_log.py` writes `option-flow-YYYY-MM-DD.jsonl` (at most one line per 30 s) from the option rows the desk already polls, with no extra Webull call. The EM day tag and the GEX / day-tag shadows read it. It needs the desk running from 09:30 (start at 7:30 as usual) to have the 09:31-09:34 quotes.
5. **New log-only shadows (never place, cancel or block anything; all `LIVE_REACHABLE = False`)**
   - **Tight-range entry** (`tightrange-shadow-`): from 12:00 ET, if the last 60 one-minute bars' range is under 0.40% of price, would a break of that range have been a better entry.
   - **GEX wall entry** (`gex-shadow-`, `v12_gex_shadow.py`): estimates 0DTE gamma-exposure walls and the flip level from public Cboe delayed SPY option data, and logs entries that would have used them. It fetches one public Cboe page about every 30 minutes in a background thread (the only new outbound network call; no account data is sent, and a failure is ignored). This release also fixes the `flip_spot` calculation.
   - **Day-tag** (`daytag-shadow-`) and **old-tag** (`oldtag-shadow-`): log the EM day tag next to the old fixed-limit tag with the dollar difference.
   - **Alternative trails** (`trail30-`, `cheaptrail-shadow-`): trail30 arms at +30% and gives back 15%; cheaptrail uses 30/25 when the entry is under $1.50.
   - **Wall-bounce** (`wallbounce-shadow-`): pretend trades off the 0DTE GEX walls.
   - Daily score for all of them: `python review_shadows_summary.py [YYYY-MM-DD]`.
6. **Tests.** New tests for all of the above. Install test list is in SETUP_GUIDE.md section 5 (390 tests, 1 skipped, ends OK).
7. **Not changed:** paid cloud AI is still hard-off, paper only, one contract, the 20/15 trail, structure stop, -50% emergency stop, same AI model and prompt, same AI timeout (see the optional note in SETUP_GUIDE.md section 4 for slow CPU-only PCs).

## 2026-12-06 (code snapshot as of Sunday Dec 6, 2026, after the close of the Dec 4 session)

Updates since the 2026-11-26b template. Still locked: every on/off setting is fixed in the code. Install it as-is.

1. **Entry quality (live, from the Nov 30 - Dec 3 updates)**
   - **Chop-day breakout rule.** Before 10:00 ET the day type is Pending and nothing is blocked. After that the desk tags the day Chop or Normal from the 09:30 range (under 0.6% at 10:00, under 1.0% from 10:30). On a Chop day a new entry must be a break-and-hold of the last 60 one-minute bars' high (calls) or low (puts).
   - **Chop-to-trend upgrade.** A Chop day is re-tagged Trend once the session range reaches 1.0% of price, or SPY holds on one side of VWAP for 60 bars with a 0.5% move. Trend days are never blocked by the chop rule.
   - **Counter-trend guard.** On a Trend day, a fade (a put on an up day, a call on a down day) needs a true day-low/high break or SPY on the right side of VWAP.
   - **Chase filter.** No new entry if SPY already moved 2.0 points or more in the trade's direction over the last 15 one-minute bars, unless it has already pulled back 0.5 point off that extreme.
   - **Breakout stand-down.** The "stretched" and "RSI extreme" vetoes stand aside on a true new session high (calls) or low (puts) with momentum.
   - The stretch yardstick is at least 3.0 points / 4 (so a quiet-ATR morning does not over-block).
2. **Fills (live)**
   - **Fill fix.** A sent entry order is no longer cancelled just because the decision "expired" or the chart changed; it gets 8 seconds to fill.
   - **Reprice bug fixed (Dec 6).** A second deadline timer kept blocking the 3-second price raise. Orders now raise to the new ask at 3 seconds (still under the price cap), and the 8-second limit is unchanged.
3. **Faster bar wait (live).** The flat-entry wait for Webull's corrected 1-minute bar now ends as soon as that bar lands (usually 3 to 4 seconds after the minute) instead of always waiting to :05. If it has not landed by 5.0 seconds, it wakes at 5.0 exactly like before. About 1.3 seconds sooner per entry; nothing else about the wait changed.
4. **Stream.** Data-stall restart after 45 seconds of no data.
5. **Removed.** The old VWAP chop filter, the runner re-entry watch, chop filter A, the bounce-continuation and 2-ATR reversal shadows, and the 50/10 trail, 2-point stretch and band-turn trackers are gone. Their code, tests and the summary script are deleted (see the cleanup step in SETUP_GUIDE.md).
6. **New log-only tests (never place, cancel or block anything)**
   - **Earlier entry trigger** logs when SPY moves 0.25 (and 0.30) point inside 60 seconds before the live trigger fires: `webull_v12_data\earlytrigger-shadow-YYYY-MM-DD.jsonl`; read it with `python earlytrigger_shadow_summary.py [YYYY-MM-DD]`.
   - **Four review shadows:** trend-day wider stop (0.5 point), quiet-tape check (range under 0.6%), SPY 1.0-point trail, 1-minute-close trail. Logs: `trendstop-`, `quiettape-`, `spytrail-`, `closetrail-shadow-YYYY-MM-DD.jsonl`; daily score: `python review_shadows_summary.py [YYYY-MM-DD]`.
   - **Fill-fix shadow** log: `fillfix-shadow-YYYY-MM-DD.jsonl`.
7. **Tests.** New tests for all of the above. Install test list is in SETUP_GUIDE.md section 5 (315 tests, 1 skipped, ends OK).
8. **Not changed:** paid cloud AI is still hard-off, paper only, one contract, same exits (20/15 trail, 40/50 profit lock, structure stop, -50% emergency stop), same AI model.

## 2026-11-26 (code snapshot as of Nov 26, 2026, ~11:30 AM ET, Thanksgiving)

Updates since the 2026-11-25 template:

1. **Ollama reliability (Nov 25 after close + Nov 26)**
   - New `v12_ollama_guard.py`: the supervisor checks Ollama every 30 s, asks for a real reply every 5 min, and restarts + re-warms it after 2 misses (waits if an Ollama update is installing). Status file: `webull_v12_data\ollama-health.json`; `health.json` `ai` now shows `ollama_up` and `last_real_reply_at`.
   - `v12_ollama_warm.py`, `Start-SPY-V12.cmd`, `Restart-SPY-V12.cmd`, `INSTALL-AND-START.cmd`: make sure Ollama answers, confirm `qwen3:4b-instruct`, warm it (keep_alive 8h, num_ctx 3072) before the desk starts.
   - Ollama now launches **hidden** (`ollama.exe serve`, no window). If the Ollama tray app is already running, the desk waits 90 s for it instead of fighting over port 11434.
   - `v12_local_ai.py`: warm() only (timeout 240 s, num_ctx 3072).
   - Recommended (manual, one time): turn OFF Ollama's "Auto-download updates" setting. A pending auto-update killed Ollama during a premarket on the source desk.

2. **Chart / dashboard (Nov 25 after close)**
   - `chart_v11.js`: Webull-style fixed bar width, shaded premarket (7:30-9:30) and after-hours (16:00-18:00) bars (display only, no VWAP/bands on them), subtle display-only 200-MA line.
   - `desk_v11.html`: quote no-blank fix (quotes no longer flash blank between updates); AI-down banner and pill.
   - `SPY_V12_TRADER.py` + new `v12_ext_bars.py`: display-only premarket/after-hours bar fetch and ma200.

3. **Chop filter and runner re-entry watch (Nov 26) - log only, hard-coded**
   - New `v12_chop_shadow.py` logs which entries a VWAP-chop rule would have flagged, and a runner re-entry watch logs whether that direction later ran. It never places, cancels or blocks anything. This is fixed in the code; there is no setting to change it.
   - Log: `webull_v12_data\chop-shadow-YYYY-MM-DD.jsonl`; daily summary: `python chop_shadow_summary.py [YYYY-MM-DD]`.

4. **Strategy flags are fixed in the code (Nov 26b).** Env, config files, command-line flags and assignment cannot turn features on or off. Paid cloud AI stays off. The desk runs as shipped. The only per-user setup is Webull paper keys and the account last-4 / owner / Tailscale placeholders.

5. **Tests**: new `test_v12_ollama_guard.py` and `test_v12_chop_shadow.py`; `test_desk_ui.js` updated. Gate-v1, entries, exits and the no-entry-without-AI rule are unchanged.

## 2026-11-25 (code snapshot as of Nov 25, 2026, ~10:50 AM ET)

Updates included since the 2026-11-23 initial template:

1. **Overview UI & AI Thinking / Trail Display (Nov 23 ~17:20 ET)**
   - Tight **AI thinking** card on Overview (M1/M5/M15 + SPY vs VWAP, latest decision reason, what it's watching next), with deeper context behind a collapsed **More context** toggle.
   - Live Position & Trail block showing entry/bid/peak, 20/15 trail, 40/50 profit lock, -50% emergency stop, and SPY structure stop; Rules tab updated to match.
   - `v12_local_ai.py`: explicit PUT vs CALL held-position prompt + narrow sanity guard rejecting contradictory local EXITs; higher-timeframe still-extended veto in `gate_v1`.

2. **Dashboard UI Refresh & P/L Chart Redesign (Nov 23 after close)**
   - Rebuilt Performance tab P/L chart (`chart_v11.js`, `v11_history.py`, `SPY_V12_DESK.py`) to match Webull's clean 1M look using recorded equity observations only (evenly spaced EOD closes for multi-day ranges, compressed intraday gaps for 1D).
   - Cleaner Overview & Account grid matching Webull Account Value and Day P/L, short AI status badge, single VWAP pill.

3. **Monthly P/L Calendar (Nov 24 after close)**
   - Added a Sunday–Saturday monthly P/L calendar at the bottom of the P/L tab (`desk_v11.html`, `chart_v11.js`, `v11_history.py`, `SPY_V12_DESK.py`), plus read-only `/calendar?month=YYYY-MM` endpoint.
   - Displays recorded Webull day P/L on real weekdays and live `account_summary.day_pl` on Today.

4. **Other Stability & Safety Refinements (Nov 24)**
   - Updated `SPY_V12_TRADER.py`, `v11_storage.py`, `v11_indicators.py`, `v12_estop.py`, and expanded unit/UI test suites (`test_v12.py`, `test_v12_local_bridge.py`, `test_v11_new.py`, `test_desk_ui.js`).

