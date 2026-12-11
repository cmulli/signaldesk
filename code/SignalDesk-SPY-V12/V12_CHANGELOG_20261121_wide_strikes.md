# V12.6 wide strike pricing (2026-11-21 21:03 ET, Cole: "check 10 strikes out both ways")
New: v12_option_watch.py, test_v12_option_watch.py. Edited: SPY_V12_TRADER.py option_poll (planner + batched snapshots).
0DTE: 10 strikes below + 10 at/above SPY, calls and puts (40 symbols) re-priced on rotation (1 of every 4 snapshot slots, whole set ~every 17-25 s).
Every slot: held/pending + 4 nearest strikes per (expiry,type) as before (0DTE + next-day) + up to 2 nearest 0DTE strikes per type whose ask is 0.50-3.30 (kept fresh every slot).
Batches of <=20 symbols, nothing truncated; same 29 requests/min budget. $3 ceiling, spread and freshness checks unchanged.
Flag: v12_option_watch.WIDE_ENABLED (True). False = old 4-nearest behaviour.
Tests: 137 OK. Backup: backups\pre-widestrikes-20261121-2103\SPY_V12_TRADER.py (includes the V12.5 shadow hook).
