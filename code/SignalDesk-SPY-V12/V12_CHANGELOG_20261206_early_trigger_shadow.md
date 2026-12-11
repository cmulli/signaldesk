# V12 change 2026-12-06: earlier entry trigger, SHADOW (log only)

**Why:** the live momentum trigger (`v12_triggers.Scheduler._burst`) wakes the AI only after SPY has moved `max(BURST_MIN 0.40, BURST_ATR 0.8 x M1 ATR14)` points
inside `BURST_WINDOW` 60 s (per-direction cooldown `BURST_COOLDOWN` 180 s). Dec 1-4 latency study (`entry_latency_dec1-4.md`, lever 7): on the fast fills about 0.61 pt of the
move had already happened before the AI was asked (about $30 per trade), against about $2 per trade from the AI's own thinking time. Cole's rule for strategy changes: shadow first,
prove it on new days, go live only with his OK. **Cole approved building this log-only test at 3:16 PM ET on Dec 6, 2026.** Nothing about the live trigger, the AI, orders or exits changed.

**What it does:** while the desk is FLAT inside the entry window, every new SPY quote feeds the same 60 s high/low burst arithmetic. The first time SPY has moved
`SHADOW_EARLY_BURST_MIN` (0.25) or an extra size (`SHADOW_EARLY_BURST_EXTRA` = 0.30) in a direction, **before the live burst has fired for that move**, it writes one row to
`webull_v12_data\earlytrigger-shadow-YYYY-MM-DD.jsonl`:
- `early_trigger_shadow`: time, side (CALL = SPY up burst, PUT = down), `threshold`, `burst_pts`, SPY mid/bid/ask, VWAP and distance, `day_tag` (Pending/Normal/Chop/Trend, the dashboard tag),
  `m1_atr14`, `live_need_pts` (what the live trigger needed at that moment), `live_burst_cooldown_s`, `episode` (0.25 and 0.30 rows of one move share it), and the nearest-strike 0DTE
  contract with bid/ask/sizes/quote age taken from the desk's own in-memory quote cache (`option_*`; null if that contract had no quote yet).
- `early_trigger_shadow_followup`, 180 s later: whether the live burst latched (`live_burst_fired`, `live_burst_after_s`, `live_burst_pts_after`), whether the live AI was asked for any
  `Setup forming` reason (`live_ai_asked`, `live_ai_trigger`, `live_ai_after_s`, `live_ai_pts_after`), SPY path in trade-direction points at +30/+60/+120/+180 s (`spy_pts_after`), `best_pts`, `worst_pts`.
- Never: no AI call (so no GPU competition), no order, no `watch_quotes` request, no API call of any kind. A shadow trigger is skipped if the live burst would fire on that very tick or already latched
  inside the window (live was first). Rows only while flat and `session()['entry']` (09:30-15:00 ET).

**Files changed (backups in `backups\pre-early-trigger-shadow-20261206-1521\`: `v12_local_rules.py`, `SPY_V12_TRADER.py`, `v12_triggers.py`):**
- `v12_local_rules.py`: flags `SHADOW_EARLY_TRIGGER_ENABLED = True`, `SHADOW_EARLY_BURST_MIN = 0.25`, `SHADOW_EARLY_BURST_EXTRA = (0.30,)`, `SHADOW_EARLY_FOLLOW_SECONDS = 180.0`, `SHADOW_EARLY_COOLDOWN_SECONDS = 180.0` (added after `CHOP_DAY_SHADOW_DOWNGRADE_PCT`). The faster bar wait (`AI_BAR_SETTLE_EARLY_WAKE_ENABLED`) is intact.
- `SPY_V12_TRADER.py` (4 small edits, each wrapped in try/except): builds `early_trigger = v12_early_trigger_shadow.EarlyTriggerShadow(...)` next to the other shadows (any failure leaves it `None`);
  `early_trigger.step(now)` right after `trackers.step(now)`; `early_trigger.observe(row)` in `record_event` (notes when the live AI was asked for a `Setup forming` reason);
  `release_identity.local_rules.shadow_early_trigger` shows the flag.
- `v12_triggers.py`: **not changed** (backed up only). The live trigger code is byte-identical.
- NEW `v12_early_trigger_shadow.py` (the shadow; imports only datetime/json/os/threading/time/v11_rules/v12_local_rules/v12_triggers; `LIVE_REACHABLE = False`).
- NEW `earlytrigger_shadow_summary.py` (after-close pricer), `replay_early_trigger.py` (offline replay), `test_v12_early_trigger_shadow.py` (16 tests), `test_earlytrigger_shadow_summary.py` (4 tests).

**Why a separate module and not inside `v12_triggers.py`:** `flat_reason` only runs when `make_packet` reaches it (not while the AI is busy), so it sees a subset of ticks; the shadow, called every loop like the other shadows,
sees every stream quote and needs the flat state, day tag and option cache, which `Scheduler` does not have. It reads the scheduler's `last_burst` and `m1_stats` read-only.

**Score it (after the close, V12 folder, venv python):** `python earlytrigger_shadow_summary.py 2026-12-07` (`--thr 0.30` for the other size). Prints one line per trigger and the day line; writes
`earlytrigger-pricing-DATE.jsonl/.json`. Method = chop/chase pricers (nearest-strike ask 5.1 s after the trigger, live exit rules on the logged quotes, proxy SPY stop 0.50). Headline = the desk's REAL entries:
lead seconds, SPY points already gone, and pretend P/L entering at the shadow time vs the live request time (same method both ways); plus shadow-only triggers (no live trigger followed): false starts / ran / drift, priced as pretend trades.

**Dec 1-4 replay (rough; `replay_early_trigger.py` + the pricer, logs only, no AI):** the logged SPY quotes are one per 10-23 s (the live stream is about 5 per second), so triggers are seen up to a grid step late
and counts are lower than live would show; the real momentum wakes from the log were used as the live state. 0.25 pt: 229 triggers in 4 days (about 57/day); 23 of the desk's 37 real entries had an earlier 0.25 trigger inside the 180 s before the AI was asked,
median 91 s earlier (p25 59, p75 122) with a median 0.59 pt of move already gone; earlier entry would have changed pretend P/L by +$664 on those 23; 20 shadow-only triggers (12 false starts) -$225 (upper bound: the AI would decline some).
Net about +$440 over 4 days. 0.30 pt: 169 triggers, 19 of 37 entries, median 86 s earlier, +$440, shadow-only 14 (8 false starts) -$180, net about +$260. In-sample, 4 days, assumes the AI says ENTER at the earlier moment and the chop/chase/zone filters pass; **a hypothesis for Monday, not a result.**

**Tests (full suite, `python -m unittest discover -p "test_*.py"`, venv python):** BEFORE 803 tests, 635 ok, 118 failures + 50 errors (168 pre-existing, mostly stale-flag tests such as the 3 chopA ones; my own run, so 4 more failures and 3 more tests than the 636 ok / 114 / 50 baseline quoted earlier). AFTER 823 tests, 655 ok, the same 118 + 50: identical failing test names, nothing regressed. +20 new tests (16 shadow, 4 pricer) all pass: flag off/on, live scheduler decisions and state identical with the shadow running, live constants and `v12_triggers.py` source unchanged, shadow module has no order/AI path, trader calls wrapped in try/except, unwritable folder / junk market / broken option lookup / broken logger all swallowed.

**Turn it off:** `SHADOW_EARLY_TRIGGER_ENABLED = False` in `v12_local_rules.py` (takes effect at the next start; flag-off writes nothing). Full rollback: restore the three files from the backup folder and delete `v12_early_trigger_shadow.py`.
**Takes effect:** Monday Dec 7 at the 7:30 AM fresh start (the running trader was not restarted).

**Look for Monday:** `earlytrigger-shadow-2026-12-07.jsonl` starts with an `early_trigger_shadow_init` row at 7:30; `events-2026-12-07.jsonl` `release_identity` shows `shadow_early_trigger: true`; from 9:30 expect on the order of 100 or more `early_trigger_shadow` rows
(the replay saw about 57/day at 0.25 plus 42/day at 0.30 on a coarse grid; live sees more) with `option_ask` filled; followups 3 minutes later. If there are no rows after 10:00, or errors/slowdowns appear in the trader loop, turn the flag off.
