# SignalDesk V12 - 2026-12-01 after close: HNI-36 fixes (Cole t1183u "Real fixes ... 0 exceptions")

Paper only. Entries only: no exit, trail, lock, estop or order-path change. No cooldowns or entry delays.
Untouched: v11_ai_limits.py, v12_ai_provider.py, .env, gate-v1, local model prompt, exits.

## LIVE
1. Chop-day break-and-hold filter (`CHOP_DAY_BREAK_ENABLED = True`, v12_local_rules.py; hook in v11_ai_engine.py ENTER branch)
   - Day type: before 10:00 ET unknown (never blocks). 10:00-10:29: chop if 09:30-09:59 SPY range < 0.6% of price.
     From 10:30: chop if 09:30-10:29 range < 1.0% of price. Trend days are never touched.
   - On a chop day a new AI entry needs a break-and-hold: the last completed M1 close beyond the high (CALL) / low (PUT)
     of the 60 completed M1 bars before it. Mid-range entries and entries into the range are refused.
   - Every evaluation is logged as a `chop_day_break` event; a block is the `ai_action_rejected` reason "Chop-day break filter: ...".
   - Replay of all 94 real trades Nov 16-Dec 1 (through this exact function, 0 mismatches vs the research replay):
     blocks 33 trades (avg -$12.9). Nov 16-25: +$187. Nov 27-Dec 1: +$238. Blocks none of the runners
     (Nov 25 +$426, Nov 19 +$202, Nov 23 +$192, Nov 16 +$165). Trend days (Nov 19/20/23/24/25) unchanged.
   - Robust: 09:30-10:30 threshold 0.9-1.2% gives identical results; break window 15/20/30/45/60 bars all positive on both periods.
   - Caveat: replay can't see replacement trades a freed-up desk might take; chop-day trades that pass the filter averaged +$10.
2. Daily safety cap (`DAILY_SAFETY_CAP_ENABLED = True`): no NEW entries for the rest of the day after realized -$250
   (`DAILY_LOSS_CAP_DOLLARS`) or 5 losing structure-stop exits in a row (`DAILY_MAX_STRUCTURE_STOPS`, a winner resets).
   Safety backstop only: with the chop filter it never fires in Nov 16-Dec 1 ($0); alone it would have saved about +$78 on Nov 30 / Dec 1.
   Tighter caps (3 stops, -$75..-$150) were rejected: they stop Nov 25 before the +$426 runner.

## Tested and NOT shipped (stay as-is / shadow)
- Fast cut of trades that go wrong immediately (window 60-300 s, drop 8-15%): hurts Nov 16-25 in every variant (-$18 to -$539);
  8-10% cuts kill the Nov 25 +$426 runner. Rejected.
- Trail variants vs live 20/15 + 40/50 lock: 50/10 tiered +$94 Nov 19-25, +$10 recent, but -$35 on the Nov 19 runner -> stays shadow
  (trail5010 tracker). Looser trails (20-30% arm, 20-25% giveback) lose on one period or both. Live trail unchanged.
- 'Outside AI approved zone' keep-alive: since the Nov 19 tolerance, rejections are almost all adverse (price moved toward the stop);
  blind keep-alive -$319 (Nov 19-25) / -$142 (recent); guarded (back in zone <=30 s, M1 agrees, stop untouched) fires rarely and is net negative. Rejected.
- Chop filter A (off since 10:57 Dec 1): day-1 blocks were about break-even sequentially (+$35, -$50, +$22). Stays off; superseded.

## Files
- v12_local_rules.py: flags + chop_day_break_eval / chop_day_break_reason / daily_safety_cap_compute / daily_safety_cap_block; public_entry_filters lists the new flags.
- v11_ai_engine.py: 5 lines in the ENTER guard chain (after chop filter A, before the chart-changed check).
- test_v12_hni36_fixes.py (new).
Rollback: set the two flags False and restart while flat, or copy back backups\*.pre-hni36-fixes-20261201-*.
Research: C:\Users\<USER>\signaldesk-work\hni36 (box: /workspace/hni36/work).

## 16:12 change (Cole t1185u): DAILY_SAFETY_CAP_ENABLED = False (no daily loss stop while paper trading). Logic kept, tested with the flag patched on.

## HNI-36b (~16:30, Cole t1187u "a choppy day can turn into a trend day")
- Deployed rule after 10:30: the day type comes only from the 09:30-10:29 range and never flips intraday. On a chop day a real
  breakout still gets in: any entry whose last M1 close is beyond the prior 60-bar high/low passes (chop-day trades that passed: 10, +$100,
  incl. Nov 16 13:18 +$165 runner and Nov 27 10:36 +$54).
- Chop->trend upgrade replayed (Nov 16-25 / Nov 27-Dec 1, vs deployed +$187 / +$238):
  session range >= 1.0%: P1 -$132 (re-admits Nov 18 13:14 -47, 14:08 -41); 1.1%: -$114; 1.2-1.5%: -$31 (Nov 17 -35,-46,+50); P2 $0.
  Hold N bars beyond the 09:30-10:29 range (+0/0.5/1.0 ATR, N=5/10/15): P1 -$31..-$49, P2 $0..+$13. None helps on both -> NOT live.
- Trend->chop downgrade (after 11:00/12:00, 60-bar range < 0.35-0.65%, no break): -$3..-$432 on Nov 16-25 (0.65% after 11:00 blocks
  the Nov 25 +$426 runner); no trend days in the recent period. NOT live.
- LOG ONLY: chop_day_break events now carry session_range_pct, range60_pct, shadow_upgrade_trend (chop day, session range >= 1.2%)
  and shadow_downgrade_chop (trend day after 12:00, 60-bar range < 0.55%, no break). They never change 'block'.
