# V12 change 2026-12-06: bar-settle early wake (flat AI wakes)

**Why:** the 2026-11-19 bar-settle wait holds every flat entry wake until :05 so the AI sees Webull's corrected (REST)
1-minute bar. Dec 1-4 logs (1,560 bars): the REST bar lands at a median 3.69 s after :00 (p90 4.15 s, p95 4.30 s; 99.2% by 5.0 s),
and after it lands the bar does not change again until the next minute. So the last ~1.3 s of the wait is dead time.

**Change (approved by Cole, Dec 6 2026 2:33 PM ET):**
- `v12_local_rules.py`: new `AI_BAR_SETTLE_EARLY_WAKE_ENABLED = True`. `AI_BAR_SETTLE_DELAY_ENABLED` / `AI_BAR_SETTLE_SECONDS = 5.0` unchanged (the 5 s cap).
- `v12_triggers.py`: new `rest_bar_landed(context, now)` (last completed M1 bar is the minute that just closed AND `source == 'rest'`);
  `bar_settling(now, context=None)` now returns False as soon as that is true (flag on). `Scheduler.flat_reason` uses new `_settle_wait`,
  which also records one `bar_settle_wake` row per wait. If REST has not landed by 5.0 s the behaviour is exactly the old :05 wake.
  Held reviews, exits, stops, trails, heartbeats and the emergency stop are untouched.
- `SPY_V12_TRADER.py`: drains `engine.scheduler.drain_settle_events()` into events-*.jsonl each loop (log only, never raises);
  `release_identity.local_rules` also logs `ai_bar_settle_early_wake`.
- New tests/tools: `test_v12_bar_early_wake.py` (11 tests), `replay_bar_early_wake.py` (Dec 1-4 replay on the logged bars).
- No hash-pinned AI files, `v11_ai_limits.py`, `v12_ai_provider.py` or `.env` touched. Paper only. No order logic changed.

**Log row (events-YYYY-MM-DD.jsonl, entry window only):** `event: bar_settle_wake` with `mode` (`rest` = woke on REST, `cap` = hit the 5 s cap,
`abandoned`), `bar_ts` (closed bar start), `minute_close_at`, `rest_seen_at` / `rest_seen_after_close_s` (first tick the scheduler saw the REST bar,
within about 0.2 s of arrival), `wake_at` / `wake_after_close_s`, `old_wake_at` (:05), `saved_seconds`, `would_save_seconds` (shows the saving even
with the flag off), `pending` (latched events waiting), `bar` (OHLCV + source of the bar the AI gets), `early_wake_enabled`.

**Replay (Dec 1-4, 1,560 minutes, real context path):** wake at REST arrival in 1,547/1,547 minutes with REST before the cap; the other 13 wake at exactly 5.0 s;
the last completed M1 bar is identical to today's in all 1,560; saved seconds median 1.30, p90 1.70 (all minutes); 48 bar-close ENTER attempts: median 1.20 s, 20 fills: median 1.15 s.

**Rollback (instant, takes effect on the next start):** set `AI_BAR_SETTLE_EARLY_WAKE_ENABLED = False` in `v12_local_rules.py` and restart while flat,
or restore `v12_triggers.py`, `v12_local_rules.py`, `SPY_V12_TRADER.py` from the backup folder `backups\pre-bar-early-wake-20261206-HHMM`.
