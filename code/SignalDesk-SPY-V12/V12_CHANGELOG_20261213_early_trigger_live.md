# V12 change 2026-12-13: earlier entry trigger LIVE, GEX wall shadow OFF (Cole OK Sun Dec 13 evening ET)

Takes effect at the Mon Dec 14 7:30 AM ET fresh start. Paper only. No AI file, protected file, .env or key touched.

## 1. Earlier entry trigger is live (v12_triggers.py, v12_local_rules.py)
- New switch `EARLY_TRIGGER_LIVE = True` (`EARLY_TRIGGER_BURST_MIN = 0.25`, `EARLY_TRIGGER_COOLDOWN_SECONDS = 180.0`). False = the exact old trigger behaviour (proven identical to the Dec 6 v12_triggers.py on 40 random tick paths, 322 AI wakes).
- Rule = the scored shadow at 0.25 pt (v12_early_trigger_shadow.BurstCore.check): while flat in the entry window, a 0.25 pt SPY move inside the 60 s burst window, before the old burst (max(0.40, 0.8 x M1 ATR14)) has fired for that move, wakes the AI as `Setup forming: early_momentum_up/down`.
- It is only a wake-up. AI decision, gate-v1, anti-chase, chop-day filter and chop skip, chase filter, counter-trend guard, zone checks, bar-settle wait and every exit are unchanged.
- The old burst keeps its own cooldown and still fires as before. An early wake never consumes its cooldown and never replaces a fresh old burst wake.
- Score: shadow Dec 7-11 at 0.25 pt was +$522 as scored at 3:05-3:12 PM each day (real entries +$637, shadow-only triggers -$115). Re-scored on full-day logs: +$449 (real entries +$616 on 45 entries, shadow-only -$167). The shadow-only cost is an upper bound (the AI declines some).
- The earlier-trigger shadow keeps logging. Its follow-up rows record when the OLD burst fired, and `earlytrigger_shadow_summary.py` now prices each live early-woken entry against the old trigger time (`early_live_vs_old_delta`, `early_only_entries`).
- Startup config row now shows `early_trigger_live`, `early_trigger_burst_min`, `shadow_gex`.

## 2. GEX wall entry shadow off (v12_local_rules.py, v12_gex_shadow.py)
- `SHADOW_GEX_ENABLED = False`: no gex_entry / gex_compare rows.
- The Cboe GEX level fetch keeps running only because the wall-bounce shadow reads the walls (`levels_for_wallbounce()`; off too if `SHADOW_WALLBOUNCE_ENABLED = False`).
- Option-flow log and the other shadows are unchanged.

## Tests
- New `test_v12_early_trigger_live.py` (13 tests). `test_v12_gex_shadow.Logging` turns the switch on in setUp, since it tests the module itself.
