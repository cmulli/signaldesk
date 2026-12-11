# V12.3 2026-11-18: constant flat AI monitor + re-ask after a missed AI entry (both OFF)

Backup: backups\pre-flat-monitor-20261118-1226. No fingerprinted file edited; v11_ai_limits.py untouched.
- v12_triggers.py: Scheduler._clock_reason (fixed-clock asks while flat in the entry window, slots at
  OFFSET + k*SECONDS after the minute; ask only in the first few seconds of a slot; one request in flight;
  watcher triggers still add wakes) and Scheduler.entry_missed (re-ask 5 s after a missed AI entry, then every
  15 s for 2 min while flat). Flat safety heartbeat itself stays 600 s (the 60 s check was removed on Nov 16 PM).
- v11_ai_engine.py: Engine.event feeds ai_action_rejected / entry_lifecycle reasons to entry_missed.
- v12_local_rules.py: AI_FLAT_MONITOR_ENABLED=False, AI_FLAT_MONITOR_SECONDS=20, AI_FLAT_MONITOR_OFFSET=5,
  AI_REASK_AFTER_MISS_ENABLED=False, AI_REASK_FIRST/EVERY/WINDOW_SECONDS=5/15/120.
- SPY_V12_TRADER.py: release identity lists them. test_v12.py: +5 tests; legacy watcher tests force the new switches off;
  the V12.2 flag test reads the switch. 70/70 pass with the switches OFF and ON.
Cost: today $6.11 over 200 calls = $0.0305/call. Monitor alone over 9:30-15:00 (19,800 s):
  15 s ~1,320 calls ~$40; 20 s ~990 ~$30; 30 s ~660 ~$20; 60 s ~330 ~$10. Budget gate still stops flat asks at $18.
Enable: set AI_FLAT_MONITOR_ENABLED (and AI_REASK_AFTER_MISS_ENABLED) True, run Restart-SPY-V12.cmd while flat.
