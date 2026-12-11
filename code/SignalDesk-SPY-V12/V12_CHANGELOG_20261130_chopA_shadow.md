# V12.8 — chop filter A (LIVE) + shadow trackers (2026-11-30 evening)

Approved by Cole 2026-11-30 15:30 ET (t1144u) after the HNI-34 post-close replay
(`C:\Users\<USER>\signaldesk-work\hni34-20261130\results\SUMMARY.md`). Built after 16:00 ET, desk flat.

## LIVE: chop filter A (entries only)
`v12_local_rules.CHOP_FILTER_A_ENABLED = True` (set False to turn off). In `v11_ai_engine.apply_decision`,
an AI ENTER is refused (`ai_action_rejected`, reason "Chop filter A: ...") when BOTH:
* >= 6 VWAP crosses (completed regular-session M1 closes flipping side of session VWAP) in the last 60 bars, and
* live SPY mid >= 1.0 session stdev (the 1x band) past VWAP in the trade direction.
Same math as replay `V2c_rc60>=6_ext>=1.0sd` (`chop_variants.py`, `mr.py: rc`, `feats.py: ext_sd`).
Every evaluation is logged as a `chop_filter_a` event in events-*.jsonl (inputs, `block`, `decisive`).
Exits, open positions, stops and the trail are untouched.
Replay check through the new code (`replay_chopA.py`): Nov 30 blocks exactly 09:48 C, 10:00 P, 10:14 P, 10:32 P
(+$126); Nov 16–27 blocks exactly the replay's 5 other trades (net all days +$241). 2 more Nov 30 AI ENTERs that
never filled (09:49 C, 10:25 P) would also be refused.

## SHADOW (log only) — `v12_shadow_trackers.py`
* `trail5010-shadow-*.jsonl` 50/10 tiered trail vs the live 20/15 on every real trade.
* `stretch2pt-shadow-*.jsonl` 2.0-point stretch cap vs the 4-ATR gate (skips it would take + hypothetical P/L; real entries it would block).
* `bandturn-shadow-*.jsonl` band tag-and-turn fade (replay B) with hypothetical outcomes.
* `chopA-shadow-*.jsonl` what each chop-A-refused entry would have done.
Nightly scores: `python shadow_trackers_summary.py [day]` (also printed at the end of `chop_shadow_summary.py`).

## Tests
`test_v12_chopA_shadow.py` (31). Existing suites unchanged.
