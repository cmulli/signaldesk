# V12 change 2026-11-18: AI-decided exits + faster in-profit reviews (both OFF)

Request (Cole, 10:25 AM ET): "I want the AI to decide when to sell... Not based off hard set numbers. Use the indicators." Plus: "15sec could be too long."

No fingerprinted AI file was edited (v11_ai_policy/client/wire/features/chart untouched). v11_ai_limits.py untouched.
Backup: backups\pre-ai-exit-20261118-1050 (v12_local_rules.py, v11_ai_engine.py, SPY_V12_TRADER.py, test_v12.py, v12_triggers.py).

## What changed
- NEW v12_exit_evidence.py: per held lane, `exit_evidence` = best SPY since entry, pullback from best ($ and in M1 ATR),
  seconds/bars since best, live vs M1 EMA9 and VWAP, M1 closes against EMA9, M1 MACD histogram last 4 (fading / against),
  M1 RSI now vs at best (divergence), last M1 bar reversal / close position / rejection at the best, M1 volume ratio,
  M5 MACD histogram, momentum_fade_flags, plus an owner management objective text (bank the gain when the move stalls or
  turns near its extreme; judge each trade on its own evidence; no fixed target).
  `momentum_turn()` = code-detected wake-up events (half-ATR pullback steps off the best, live SPY crossing M1 EMA9 against
  the trade, M1 bar closing beyond the prior bar against the trade, MACD histogram roll-over). Wake-ups only ask the AI; the AI decides.
- v11_ai_engine.py: tracks best SPY while held; adds `exit_evidence` to held lanes in the packet when AI_EXIT_EVIDENCE_ENABLED.
  It rides inside management data (same path as management_evidence); the prompt/wire are unchanged.
- v12_triggers.py: when AI_FAST_REVIEWS_ENABLED and the held option bid > entry: heartbeat 10 s, momentum-turn wake-ups
  >= 5 s after the last review. Still one request in flight at a time. Flags off = identical to before.
- v12_local_rules.py: AI_EXIT_EVIDENCE_ENABLED=False, AI_FAST_REVIEWS_ENABLED=False, AI_FAST_HEARTBEAT_SECONDS=10.0, AI_FAST_MIN_GAP_SECONDS=5.0.
- SPY_V12_TRADER.py: release identity lists the four settings.
- test_v12.py: +7 tests (AIExitEvidence). 65/65 pass.
- ai_exit_replay.py: replays recorded trades to the AI (variants base/evidence/objective, --fast schedule). Not used by the trader.

## Replay (real AI, recorded quotes; fill = first bid after decision + latency + 2 s)
- Evidence fields alone (no objective): AI kept HOLDing exactly like baseline - no change.
- Objective, 15 s schedule, all 14 V12 trades: +49 vs actual +40. Today 09:47 put -6 -> +18; Nov 16 13:18 runner +165 -> +137.
- Objective + fast schedule: today 09:47 put -6 -> +42 (run 1, EXIT 09:50:07) / +15 (run 2, EXIT 09:50:59);
  Nov 16 13:18 +165 -> +157; Nov 16 12:17 +25 -> +25; Nov 17 14:55 +50 -> +51.
- It sells on the first real bounce after the low (0.8-1.7 M1 ATR off the best), not at the low. Fill timing swings results a lot
  (today run 1 decided at bid 2.88; the fill 9 s later was 3.22 because SPY dropped again).
- AI spend for all replays today: about $3.38.

## Cost / latency
- Live held calls average ~$0.020-0.025. 10 s in-profit heartbeat + wake-ups ~ +150 calls on a heavy day like Nov 16 -> ~+$3.6
  (~$15 of the $20 cap; entries block at $18). Light days (Nov 17/18) add well under $1.
- Held-call latency: median 4-5 s, p90 6-11 s, max 15 s. One request in flight, so nothing piles up; 5 s gap is effectively "as soon as the last answer is back".
  Decisions older than 15-17 s are already discarded by the engine.

## Enable (only when Cole approves)
1. While V12 is flat, set in v12_local_rules.py: AI_EXIT_EVIDENCE_ENABLED = True and AI_FAST_REVIEWS_ENABLED = True.
2. Run Restart-SPY-V12.cmd. Disable: set back to False and restart. Rollback: copy files back from the backup folder.
