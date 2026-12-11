# V12 change 2026-11-19: bar-settle delay for flat AI wakes

**Why:** 9:40:00 ET today the AI returned ENTER (SPY 736 put) but the engine rejected it with
"Completed chart changed during inference". Webull's corrected 1-minute bar lands about 3-4 s after :00,
while bar-close triggers (M1 break etc.) woke the AI at :00, so the completed bar changed mid-inference.

**Change (approved by Cole 9:42 AM ET):**
- `v12_local_rules.py`: `AI_BAR_SETTLE_DELAY_ENABLED = True`, `AI_BAR_SETTLE_SECONDS = 5.0`.
- `v12_triggers.py`: new `bar_settling(now)`; `Scheduler.flat_reason` still latches every event on every tick,
  but returns no wake in seconds 0-4 of each minute. Latched events (PENDING_TTL 30 s) fire at :05 on the settled bar.
- Only flat (entry) wakes are delayed. Held-position reviews, heartbeats, exits, trail, stops and the emergency stop are untouched.
- `SPY_V12_TRADER.py`: `release_identity.local_rules` now logs `ai_bar_settle_delay` and `ai_bar_settle_seconds`.
- `test_v12.py`: legacy tests run with the delay OFF (fixtures sit on exact :00); new `BarSettle` class (5 tests).
  Suite: 84 OK (was 79).
- No fingerprinted AI files touched. Paper only.

**Rollback:** set `AI_BAR_SETTLE_DELAY_ENABLED = False` and restart while flat, or restore from
`backups\pre-bar-settle-20261119-0944`.
