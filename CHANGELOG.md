# SignalDesk V12 Changelog

## 2026-12-21 (owner's desk)

Cole's PC desk as of Mon Dec 21, 2026, after the close review (about 4:55 PM ET).

### Earlier entry trigger turned back off, paired trail/lock exit shadow added (effective Tue Dec 22 7:30 AM ET start)
- **Earlier entry trigger OFF** (`v12_local_rules.EARLY_TRIGGER_LIVE = False`; it was `True` from Dec 13). The desk uses the old trigger again. It lost on all 6 live days Dec 14-21; counted one position at a time, turning it off saves about +$281 over those days (+$118 leaving out Dec 15). The earlier-trigger shadow keeps logging. Set `EARLY_TRIGGER_LIVE = True` to turn it back on.
- **Paired exit shadow ON, log only** (`v12_local_rules.SHADOW_PAIRTRAIL_ENABLED = True`, new `v12_pairtrail_shadow.py`): SPY 1.0-pt trail arming at +30% option peak (`SHADOW_PAIRTRAIL_SPY_ARM = 0.30`, `SHADOW_PAIRTRAIL_PTS = 1.0`) + profit lock 40/50 (`SHADOW_PAIRTRAIL_LOCK_ARM = 0.40`, `SHADOW_PAIRTRAIL_LOCK_GIVEBACK = 0.50`). Writes `webull_v12_data/pairtrail-shadow-YYYY-MM-DD.jsonl`. Never changes a live exit, entry, order or trigger.
- `SPY_V12_TRADER.py`: 3 guarded hooks for the paired shadow (create it at startup, `pair_trail.observe(row)` on each row, `pair_trail.step(now)` in the loop), each wrapped in `try/except` like the other shadows.
- Live exits unchanged: option trail 30/15, profit lock +40/35, AI structure stop, -50% broker stop, AI exits, session exit.
- Tests: `test_v12_early_trigger_live.py` `test_shipped_flags` now expects `EARLY_TRIGGER_LIVE` False. Desk suite on the PC: 394 tests OK.

Files changed vs the 2026-12-15 mirror: SPY_V12_TRADER.py, v12_local_rules.py, test_v12_early_trigger_live.py. New: v12_pairtrail_shadow.py.

Same method as 20261215: every desk file on the PC was re-hashed and compared with the 2026-12-15 mirror. Only these 4 files differ or are new; the 12 sanitized files are unchanged on the PC since Dec 10. The 4 files were copied straight from the PC desk (CRLF normalized to LF as in earlier mirrors). Scanned: no account last-4, tailnet, user path, keys or emails.

## 2026-12-15 (owner's desk)

Cole's PC desk as of Tue Dec 15, 2026, about 6:40 PM ET.

### Option trail 30/15 live (effective Wed Dec 16 7:30 AM ET start)
- **Option trail now arms at +30%** (`v12_local_rules.TRAIL30_LIVE = True`, `OPTION_TRAIL_ARM = 0.30 if TRAIL30_LIVE else 0.20`). It still sells 15% off the peak bid. Profit lock (+40% / 35% giveback), AI structure stop, -50% broker stop, AI exits, session exit and every entry rule are unchanged. Set `TRAIL30_LIVE = False` for the old +20/15 trail.
- Same rule as the log-only `trail30` shadow (`v12_alttrail_shadow.py`), which scored +$433 over Dec 9-15 with 12 changed exits. That shadow now reads "same as live". Other shadows that read `OPTION_TRAIL_ARM` (cheaptrail baseline, wall-bounce, review, chop/chase pricing) price with 30/15 from Dec 16.
- Tests: new `test_v12_trail30_live.py` (7 tests, including a 40,000+ point check that the live exit sells exactly when the trail30 shadow rule sells). `test_v12`, `test_chop_block_pricing` now expect 0.30. Five fixture tests that check the old 20/15 mechanics (`test_v12`, `test_chop_block_pricing`, `test_v12_alttrail_shadow`, `test_v12_review_shadows`, `test_v12_wallbounce_shadow`) pin the old arm with `_old_trail_arm`. Desk suite on the PC: 434 tests OK (427 before).
- Doc: `V12_CHANGELOG_20261215_trail30_live.md`.

Files changed vs the 2026-12-13 mirror: v12_local_rules.py, test_v12.py, test_chop_block_pricing.py, test_v12_alttrail_shadow.py, test_v12_review_shadows.py, test_v12_wallbounce_shadow.py. New: test_v12_trail30_live.py, V12_CHANGELOG_20261215_trail30_live.md.

Same method as 20261213: the desk-tree was copied from github-mirror-20261213 after re-hashing the PC desk before the edit (189 code files identical; the 12 sanitized files unchanged on the PC since before Dec 10), and the 8 changed or new files were overlaid straight from the PC desk. Scanned: no account last-4, tailnet, user path, keys or emails.

## 2026-12-13 (owner's desk)

Cole's PC desk as of Sun Dec 13, 2026, 7:17 PM ET.

### Earlier entry trigger live, GEX wall shadow off
- **Earlier entry trigger is LIVE** (`v12_triggers.py`, `v12_local_rules.EARLY_TRIGGER_LIVE = True`, `EARLY_TRIGGER_BURST_MIN = 0.25`, `EARLY_TRIGGER_COOLDOWN_SECONDS = 180`). While flat in the entry window, a 0.25 pt SPY move inside 60 s, before the old burst (max(0.40, 0.8 x M1 ATR14)) has fired, wakes the AI as `early_momentum_up/down`. All AI and engine gates and all exits are unchanged. The old burst keeps its own cooldown. Set `EARLY_TRIGGER_LIVE = False` for the exact old behaviour.
- **GEX wall entry shadow OFF** (`SHADOW_GEX_ENABLED = False`). `v12_gex_shadow.py` keeps fetching the walls only for the wall-bounce shadow.
- `earlytrigger_shadow_summary.py` prices early-woken live entries against the old trigger time. The startup config row shows the new flags. `v12_early_trigger_shadow.identity()` reports `early_trigger_live`.
- Tests: new `test_v12_early_trigger_live.py` (13). `test_v12_gex_shadow` and `test_v12_early_trigger_shadow` were adjusted.
- Doc: `V12_CHANGELOG_20261213_early_trigger_live.md`.

Files changed vs the 2026-12-10 mirror: SPY_V12_TRADER.py, v12_local_rules.py, v12_triggers.py, v12_gex_shadow.py, v12_early_trigger_shadow.py, earlytrigger_shadow_summary.py, test_v12_gex_shadow.py, test_v12_early_trigger_shadow.py. New: test_v12_early_trigger_live.py, V12_CHANGELOG_20261213_early_trigger_live.md.

Same method as 20261210: the desk-tree was copied from github-mirror-20261210 (the PC was unchanged since that build: all 195 code files re-hashed and identical, the 11 sanitized files unchanged on the PC), and the 10 changed or new files were overlaid straight from the PC desk. They were scanned: no account last-4, tailnet, user path, keys or emails.

## 2026-12-10 (owner's desk)

The repository mirrors the owner's own PC desk exactly, as of December 10, 2026.

1. **Trend-day +0.5 pt stop shadow off.** `SHADOW_TREND_STOP_ENABLED = False`. This shadow is log-only (it never places, cancels, or blocks a trade). It has been losing since Dec 7, so the log is switched off.
2. **Quiet-tape shadow off.** `SHADOW_QUIET_TAPE_ENABLED = False`. Also log-only, and losing since Dec 7, so that log is switched off too.
3. **Local AI unchanged.** The model is `qwen3:4b-instruct`. The Ollama reply timeout is 11 s (`OLLAMA_TIMEOUT = 11.0`).

## 2026-12-10 (code snapshot as of Thursday Dec 10, 2026)

Updates since 2026-12-08.

1. **New log-only shadows (never place, cancel or block anything; all `LIVE_REACHABLE = False`, switches `SHADOW_FASTTAG_ENABLED` / `SHADOW_ENTRYQ_ENABLED` on)**
   - **Fast day tag** (`fasttag-shadow-`, `v12_fasttag_shadow.py`): 5-minute expected-move pace re-checks from 09:45 plus the premarket gap, compared with the live EM tag.
   - **Entry-quality shadows** (`v12_entryq_shadow.py`): `chopreversal-`, `qualitybar-`, `reentry-` and `quoteage-shadow-YYYY-MM-DD.jsonl`.
   - `python review_shadows_summary.py [YYYY-MM-DD]` now also scores fasttag, chopreversal, qualitybar and reentry, prints fast-tag timing and the buy quote-age summary; `chopreversal_pricing.py` prices chop-reversal rows.
2. **Tests.** New `test_v12_fasttag_shadow` and `test_v12_entryq_shadow`.
3. **Not changed:** every live rule (profit lock 40/35, 20/15 trail, structure stop, chop and counter-trend filters, EM day tag, chase filter), paper-only locks, cloud AI off. The model stays `qwen3:4b-instruct`.

## 2026-12-08 (code snapshot as of the evening of Tuesday Dec 8, 2026)

Updates since 2026-12-06.

1. **Profit lock is now 40/35 (live).** It still arms once the option's bid is 40% above the entry, and now sells after **35%** of the peak gain is given back (was 50%). Example: entry $2.00, peak $3.00, sells at $2.65 (was $2.50). Changed in `v12_local_rules.PROFIT_LOCK_GIVEBACK`; the dashboard Rules card now reads the 40/35 numbers from the desk's config instead of showing fixed text.
2. **Expected-move (EM) day tag is now live.** The Chop / Normal / Trend tag scales to the day's expected move instead of the fixed 0.6% / 1.0% limits. EM = the 0DTE at-the-money straddle mid (median of 09:31-09:34 ET quotes) as a percent of the 09:30 open, read from the desk's own option-flow log. At 10:00-10:29 the day is Chop if the 09:30-09:59 range is under 1.0 x EM; from 10:30 it is Chop if the 09:30-10:29 range is under 0.8 x EM; a Chop day becomes Trend at a session range of 1.6 x EM (or the existing VWAP-hold upgrade). Before 10:00 it is still Pending. If EM cannot be computed (no quotes), the old 0.6% / 1.0% rule is used and a `fallback_0.6pct` note is logged. The chop-day break-and-hold filter itself is unchanged. The OLD rule keeps running next to it as a log-only shadow (`oldtag-shadow-YYYY-MM-DD.jsonl`, scored by `review_shadows_summary.py`). Setting: `DAYTAG_EM_LIVE = True`, knobs `DAYTAG_EM_A = 1.0`, `DAYTAG_EM_B = 0.8`, `DAYTAG_EM_U = 1.6`.
3. **Dashboard.** The Rules card shows the real profit-lock numbers; the AI card says "Blocked by chop filter" when the chop filter refused an entry; a day-tag pill shows the Chop / Normal / Trend tag and, when EM is in use, the EM figure.
4. **Option flow log (log only).** New `v12_option_flow_log.py` writes `option-flow-YYYY-MM-DD.jsonl` (at most one line per 30 s) from the option rows the desk already polls, with no extra Webull call. The EM day tag and the GEX / day-tag shadows read it. It needs the desk running from 09:30 (start at 7:30 as usual) to have the 09:31-09:34 quotes.
5. **New log-only shadows (never place, cancel or block anything; all `LIVE_REACHABLE = False`)**
   - **Tight-range entry** (`tightrange-shadow-`): from 12:00 ET, if the last 60 one-minute bars' range is under 0.40% of price, would a break of that range have been a better entry.
   - **GEX wall entry** (`gex-shadow-`, `v12_gex_shadow.py`): estimates 0DTE gamma-exposure walls and the flip level from public Cboe delayed SPY option data, and logs entries that would have used them. It fetches one public Cboe page about every 30 minutes in a background thread (the only new outbound network call; no account data is sent, and a failure is ignored). This release also fixes the `flip_spot` calculation.
   - **Day-tag** (`daytag-shadow-`) and **old-tag** (`oldtag-shadow-`): log the EM day tag next to the old fixed-limit tag with the dollar difference.
   - **Alternative trails** (`trail30-`, `cheaptrail-shadow-`): trail30 arms at +30% and gives back 15%; cheaptrail uses 30/25 when the entry is under $1.50.
   - **Wall-bounce** (`wallbounce-shadow-`): pretend trades off the 0DTE GEX walls.
   - Daily score for all of them: `python review_shadows_summary.py [YYYY-MM-DD]`.
6. **Tests.** New tests for all of the above.
7. **Not changed:** paid cloud AI is still off, paper only, one contract, the 20/15 trail, structure stop, -50% emergency stop, same AI model and prompt, same AI timeout (11 s).

## 2026-12-06 (code snapshot as of Sunday Dec 6, 2026, after the close of the Dec 4 session)

Updates since 2026-11-26.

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
   - **Four review shadows:** trend-day wider stop (0.5 point), quiet-tape check (range under 0.6%), SPY 1.0-point trail, 1-minute-close trail. Logs: `trendstop-`, `quiettape-`, `spytrail-`, `closetrail-shadow-YYYY-MM-DD.jsonl`; daily score: `python review_shadows_summary.py [YYYY-MM-DD]`. The trend-day stop and quiet-tape logs were switched off on Dec 10, 2026 (see the entry above).
   - **Fill-fix shadow** log: `fillfix-shadow-YYYY-MM-DD.jsonl`.
7. **Tests.** New tests for all of the above.
8. **Not changed:** paid cloud AI is still off, paper only, one contract, same exits (20/15 trail, 40/50 profit lock, structure stop, -50% emergency stop), same AI model.

## 2026-11-26 (code snapshot as of Nov 26, 2026, ~11:30 AM ET, Thanksgiving)

Updates since 2026-11-25:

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

3. **Chop filter and runner re-entry watch (Nov 26) - log only**
   - New `v12_chop_shadow.py` logs which entries a VWAP-chop rule would have flagged, and a runner re-entry watch logs whether that direction later ran. It never places, cancels or blocks anything.
   - Log: `webull_v12_data\chop-shadow-YYYY-MM-DD.jsonl`; daily summary: `python chop_shadow_summary.py [YYYY-MM-DD]`.

4. **Paid cloud AI stays off.** The desk runs the local model. Webull paper keys go in `.env`. The account last-4 is `ACCOUNT_SUFFIX` in `v11_broker.py`.

5. **Tests**: new `test_v12_ollama_guard.py` and `test_v12_chop_shadow.py`; `test_desk_ui.js` updated. Gate-v1, entries, exits and the no-entry-without-AI rule are unchanged.

## 2026-11-25 (code snapshot as of Nov 25, 2026, ~10:50 AM ET)

Updates included since 2026-11-23:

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
