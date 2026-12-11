# SignalDesk V12 - 2026-11-26 (market closed, Thanksgiving): chop-filter SHADOW + runner re-entry watch + hidden Ollama

Backup before edits: backups\pre-chop-shadow-20261126 (SPY_V12_TRADER.py, v12_ollama_guard.py, v12_ollama_warm.py, Start/Restart/INSTALL cmd, v12_control.py, v12_shadow.py, test_v12_ollama_guard.py).
Untouched: v11_ai_limits.py, v12_ai_provider.py, .env, keys, gate-v1, entries, exits, no-entry-without-AI rule, dashboard.

## 1. Chop filter in SHADOW mode (v12_chop_shadow.py, new)
- Rule (log only): >= 2 VWAP crosses, entry toward a 1x band, price strictly inside the 1x bands and within 0.30 of the band
  width from that band, last M1 bar has not closed beyond the band => would_block = true. Matches the Nov 25 replay on all 61 real trades.
- CHOP_FILTER_MODE = 'shadow' (off / shadow / live). 'live' is forced back to 'shadow' (effective_mode); no enforcement code exists.
  Going live needs a code edit approved by Cole.
- Hooks in SPY_V12_TRADER.py: record_event() calls chop.observe(row) AFTER the event is logged (try/except, returns None);
  main loop calls chop.step(now) next to shadow.step. Return values are never used. Only side effect outside the log is
  engine.s['watch_quotes'][contract] while a re-entry watch is open (quote polling only, same as v12_shadow).
- Log: webull_v12_data\chop-shadow-YYYY-MM-DD.jsonl: chop_candidate (AI ENTER decisions), chop_taken (fills, with buy_id),
  chop_taken_outcome (real P/L joined by buy_id/entry_id), would_block_watch_started, would_reenter, would_reenter_outcome.
  Fields: time, side, contract, vwap_cross_count, band_dist_frac, would_block, entry_id (lane:snapshot_id), buy_id.

## 2. Runner re-entry watch (log only)
- After a taken entry that would_block, watch 20 min (until 15:00 ET) for: T1 M1 close beyond the 1x band, T2 T1 + next bar
  follow-through, T3 VWAP slope/distance expanding, T4 blocked option bid +15%. Each logs would_reenter (time, trigger, SPY, contract,
  ask/bid, delay_s) and a hypothetical 1-contract trade with the live host exits -> would_reenter_outcome (P/L, share of move caught).
- Read-only replay (Nov 16-25, 13 blocked trades: 4 winners, 9 losers): replay-results\runner-reentry-replay-20261126.txt/.json.
  RESULT: no trigger made money. The 4 blocked winners were small (+7, +50, +9, +6), not real runners; every trigger lost money net
  (T1 -375, T2 -393, T3 -60 [fires once, on a loser], T4+15% -415). Logged anyway so new days can prove or kill it.
- chop_shadow_summary.py [YYYY-MM-DD]: read-only daily summary (would-have-blocked count, eventual P/L, would_reenter counts and hypothetical P/L).

## 3. Ollama launches hidden (v12_ollama_guard.launch)
- Start/Restart/INSTALL scripts (via v12_ollama_warm.py) and the in-desk guard now start `ollama.exe serve` with CREATE_NO_WINDOW +
  SW_HIDE (detached). The visible tray app is never started by us.
- If the tray app is running, we wait 90 s for it to bring its own server back before starting serve (no fight over port 11434).
- Auto-restart, model check (qwen3:4b-instruct) and keep_alive 8h / num_ctx 3072 unchanged. Ollama auto_update_enabled left at 0.

## Tests
test_v12_chop_shadow.py (22 new): rule math, live forced to shadow, off logs nothing, observe/step return None and never touch engine
(strict engine stand-in raises on any attribute) or market, garbage input never raises, trader hook lines are bare statements, no module
imports it except the trader, re-entry is log-only, hidden-launch flags, tray-app grace.