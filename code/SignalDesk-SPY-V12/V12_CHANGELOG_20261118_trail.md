# V12 changelog 2026-11-18 (3:36-3:45 PM ET): option trail +20/15 (Cole's variant A)

Approved by Cole on Nov 18. Takes effect at the next V12 start (7:30 AM ET Nov 19). The live process was NOT restarted.

## Rule
Once the held option's peak bid has reached entry x 1.20, sell if the bid falls to peak_bid x 0.85.
This is an extra exit on top of everything already there. The AI exits, the AI structure stop, the
-50% broker emergency stop, the 3:45 session exit and the +40/50 PROFIT_LOCK are all unchanged.
Whichever fires first wins. Exit reason looks like: `Trail +20/15: bid 2.55 fell 15% from peak 3.00 (entry 2.00)`.

Which one fires first: near a +40% peak the profit lock's floor is higher, so the lock fires first.
Above roughly +43% the trail's floor (85% of the peak) is higher, so the trail fires first. Between +20% and +40% only the trail is armed.

## Price source (matches the live profit lock)
It uses the same `p['peak_bid']` and `q['bid']` as the profit lock, in the same engine branch
(v11_ai_engine.py manage_positions line 395). The peak only updates from eligible quotes: in session, fresh within 5 s, delay 0, bid_size >= 1.
The exit_trigger, order and price path are the existing ones.
Replay vs live: the exit-lab replay (exit-lab/prot.py) used every recorded option quote. Live can only
see eligible quotes, so the live peak can be a little lower than the replay's (seen on the Nov 17 10:34 runner).
That makes the live trail fire at slightly different prices than the replay.

## Emergency-stop cancel
The trail does not change the sell path. Like every V12 exit, the sell is sent only after the broker
-50% stop is confirmed cancelled (v12_estop.estop_blocks_exit). Skipping that wait could leave two live sell orders at Webull,
so the existing safe path stays.

## Evidence (exit-lab replay, Nov 16-18 V12 trades, layered on V12's exits, Nov 17 10:06 bogus mark excluded)
Total +407 vs -102 actual (Nov 16 +96, Nov 17 +436, Nov 18 -125). Better on 3/3 days.
Nov 17 10:34 runner +491 (actual +49), Nov 16 13:18 +189 (actual +165), Nov 18 9:47 put +11 (actual -6), Nov 18 12:30 call +5 (unchanged).
Without the 10:34 runner: -35 vs -102. Only 3 days of data.

## Files
- v12_local_rules.py: OPTION_TRAIL_ENABLED=True, OPTION_TRAIL_ARM=0.20, OPTION_TRAIL_GIVEBACK=0.15; option_trail_reason(); docstring item 7.
- v11_ai_engine.py line 395: `profit_lock_reason(...) or option_trail_reason(...)`. This file is not one of the fingerprinted AI files.
- SPY_V12_TRADER.py: release_identity.local_rules now logs option_trail, option_trail_arm and option_trail_giveback.
- test_v12.py: new OptionTrail class (10 tests). test_profit_lock_latches_exit now turns the trail off for its run so it still tests the lock alone.
- Not touched: v11_ai_policy, v11_ai_client, v11_ai_wire, v11_ai_features, v11_ai_chart (hashes unchanged).

## Tests
`..\SignalDesk-SPY-Setup\.venv\Scripts\python.exe -m unittest test_v12`: Ran 79 tests, OK (no failures and no expected failures).

## Rollback
Fast: set OPTION_TRAIL_ENABLED = False in v12_local_rules.py, then restart V12 (or let the morning start load it).
Full: copy the 4 files from backups\pre-trail-20-15-20261118-1536\ back into this folder, then restart V12.
