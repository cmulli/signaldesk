# V12 change 2026-12-15 evening: option trail 30/15 LIVE (Cole OK Tue Dec 15, 6:19 PM ET)

Takes effect at the Wed Dec 16 7:30 AM ET fresh start. Paper only. No AI file, protected file, .env or key touched.

## Change (v12_local_rules.py)
- New switch TRAIL30_LIVE = True. OPTION_TRAIL_ARM = 0.30 if TRAIL30_LIVE else 0.20 (was 0.20).
- The live option trail now arms once the held option's peak bid reaches entry x 1.30 (was x 1.20), then sells when the bid falls 15% off the peak (unchanged).
- Unchanged: OPTION_TRAIL_GIVEBACK 0.15, profit lock +40% / 35% giveback, AI structure stop, -50% broker stop, AI exits, session exit, all entry rules.
- Set TRAIL30_LIVE = False for the exact old +20/15 trail (next start).

## Evidence
- Log-only shadow v12_alttrail_shadow 'trail30' (same rule: arm +30%, giveback 15%, profit lock unchanged) Dec 9-15: +$433 over 5 days, 12 changed exits (Dec 10 +$228, Dec 11 +$126, Dec 14 +$125, Dec 15 -$46). Without its best trade +$205; with the later trades its longer holds would have skipped, about +$372.

## Side effects
- The trail30 shadow now equals live (applies = False, 'same as live'). The cheaptrail shadow's $1.50-and-up baseline is now 30/15. Wall-bounce, review and chop/chase pricing shadows read OPTION_TRAIL_ARM, so they price with 30/15 from Dec 16.
- Desk UI exit rules (public_exit_rules) show the +30% arm after the restart.

## Tests
- New test_v12_trail30_live.py (7 tests): flags, off switch, live == trail30 shadow rule on a 40,000+ point price grid, Dec 15 trades, profit lock unchanged.
- test_v12.OptionTrail.test_config and test_chop_block_pricing now expect 0.30.
