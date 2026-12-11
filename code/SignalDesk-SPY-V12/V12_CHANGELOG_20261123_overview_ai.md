# V12 changelog 2026-11-23 ~17:20 ET: Overview thinking/trail UI, put-exit guard, counter-trend filter

## What
- Desk Overview (`desk_v11.html`): a tight **AI thinking** card (M1/M5/M15 + SPY vs VWAP, latest
  WAIT/ENTER/HOLD/EXIT reason, and what it's watching next). Deeper context (VWAP, opening range,
  gate-v1, anti-chase, counter-trend filter, candidates) sits behind a collapsed **More context**
  toggle. API budget wording is removed from `#aiStatus` (budget data, the $0 cap, and
  cloud-disabled code are unchanged). Open positions show one Live Position & Trail block:
  entry/bid/peak, 20/15 trail (arm at entry x 1.20, live stop peak x 0.85, stop-at-arm entry x 1.02),
  40/50 profit lock, -50% emergency stop, and SPY structure stop. Flat stays quiet. Constants come
  from `exit_rules` on `/state` (same numbers as `v12_local_rules.py` / `v12_estop.py`), with identical
  JS fallbacks. Never uses legacy `trail_active`.
- Rules tab: "Dynamic profit taking" now describes the active 20/15 trail and 40/50 lock instead of
  "No fixed profit target or automatic profit trail."
- `SPY_V12_TRADER.py` publishes `exit_rules` and a read-only `ai_thinking` snapshot (via
  `v12_local_ai.desk_thinking`) onto `desk.json`. After hours / missing indicators render as "—" or
  "VWAP waiting", never raw nulls. Fingerprinted AI files, `v11_ai_limits.py`, and
  `v12_ai_provider.py` were not edited.
- `v12_local_ai.py`: held-position prompt is explicit for PUTs vs CALLs (bearish continuation favors
  a long put — WAIT; EXIT only on a genuine turn up, and never call a red bid "profit realized").
  A narrow sanity guard rejects contradictory local EXITs (profit claimed while bid < entry,
  "reversal not confirmed", or purely bearish wording on a red PUT / purely bullish wording on a
  red CALL). Genuine adverse reversals still exit. `gate_v1` adds a still-extended higher-TF veto:
  block PUT only if M5 and M15 are bullish, SPY is above VWAP, and M5 RSI >= 65; symmetric CALL
  block below VWAP with M5 RSI <= 35. Missing indicators never block.

## Evidence
- `python -m unittest test_v12 test_v12_local_only test_v12_local_bridge test_v12_shadow test_v12_option_watch`
  — Ran 148 tests in 10.558s, OK (137 prior + 11 new ExitSanity / StillExtended / DeskThinking / wiring cases).
- `node test_desk_ui.js` — PASS (thinking box, trail math: entry 2 / peak 2.50 live trail $2.13, lock arm $2.80, then peak 3 live lock $2.50; Rules 20/15 and 40/50 wording; `#aiStatus` has no "API budget").
- Fingerprinted AI files, `v11_ai_limits.py`, and `v12_ai_provider.py` SHA256 matched the 17:13 ET backup after the build.

## Rollback
- Copy files from `backups\pre-overview-and-ai-fixes-20261123-1713\` back while flat and restart
  with `Stop-SPY-V12.cmd` then `Start-SPY-V12.cmd --no-pause`.
