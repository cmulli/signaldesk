# V12.2 reversal exit — 2026-11-18 (built, tested, **OFF** until Cole approves)

**Why:** 09:47 put today (SPY261118P00729000, $2.80). It was up ~$60 (bid 3.43 at 09:50:32), the AI kept
holding, tightened its stop to SPY 730.06, SPY bounced, and it sold at $2.74 (−$6). The +40% profit lock never
armed. Cole: "I want the AI to see that reversal and just sell. No matter if a stop is in place or not."

**Rule (v12_local_rules.py, item 5):** plain code, checked on every SPY tick in `manage_positions`, independent of
the AI structure stop.
* Armed once the held option's bid has been **+10%** above entry (`REVERSAL_EXIT_ARM = 0.10`).
* Sells when live SPY pulls back **1.25 × M1 ATR(14)** (measured at entry) off its best price since entry
  (new low for puts, new high for calls) (`REVERSAL_EXIT_ATR = 1.25`).
* **Hands off to the profit lock:** once the lock is armed (+40%), the reversal exit stands down and the trailing
  lock manages the runner. This is what stops it cutting big winners.
* Sell = same path as every other exit (limit at bid − 0.01, same broker guards). Logged as `exit_trigger`
  with reason "Reversal exit: ...". `REVERSAL_EXIT_ENABLED = False` ships OFF.

**Replay** (`replay_reversal_exit.py`, uses the shipped rule code; exits only, real entries):

| Setting | V12 days total (14 trades) | Nov 16 / 17 / 18 | Today's 09:47 put | V12 big winners (+165, +50) | Older days (223 trades, V3–V11.3) | Older big winners (19) |
|---|---|---|---|---|---|---|
| Lock only (live now) | +$40 | +59 / −13 / −6 | −$6 | — | +$970 | — |
| **Recommended: +10% arm, 1.25×ATR, hand-off** | **+$81** | +99 / −13 / −5 | −$5 | unchanged | **+$1,167** | −$77 (2 of 19 trimmed) |
| +10% arm, 1.0×ATR, hand-off | +$11 | −7 / −6 / +24 | +$24 | −$95 | +$1,148 | −$186 |
| +10% arm, 1.5×ATR, hand-off | +$51 | +81 / −13 / −17 | −$17 | unchanged | +$1,159 | −$57 |
| +10% arm, $0.30 bounce, no hand-off ("sell any bounce") | +$84 | +42 / +3 / +39 | +$39 | −$27 | +$946 | −$677 |
| Lock earlier (+15% arm / 50% giveback) | +$56 | +72 / −36 / +20 | +$20 | unchanged | +$555 | −$561 |

Limits: V12 logs SPY every ~30 s, so between samples SPY is implied from the held option's 2 s bids (delta 0.5,
clamped to the real M1 high/low). Older logs have real SPY every ~2.5 s. Simulated exits fill at the first bid
≥ 2 s after the trigger. Only 14 V12 trades so far.

**Honest read:** the recommended setting helps on every sample and never touches the big V12 runners, but it
would **not** have saved today's 09:47 put (−$5 vs −$6): the open was wide (M1 ATR 1.08), so it needed a 1.35
bounce and fired only 11 s before the AI stop. The settings that do save today (1.0×ATR, $0.30) cut the 13:18
Nov 16 runner (+$165) and, on older days, cut big winners by $186–$677.

Files: v12_local_rules.py, v11_ai_engine.py (2 hook lines), SPY_V12_TRADER.py (release identity),
test_v12.py (7 new tests), replay_reversal_exit.py (new). Fingerprinted AI files not touched.
Enable: set `REVERSAL_EXIT_ENABLED = True` in v12_local_rules.py, then Restart-SPY-V12.cmd while flat.
