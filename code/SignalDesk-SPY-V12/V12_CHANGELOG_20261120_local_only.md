# V12 changelog 2026-11-20 07:15 ET: cloud AI hard-off (local-only, phase 1)

Cole, Nov 19 8:53 PM ET: "switch to the local AI that doesn't cost anything... I can't spend any more on this."

## Done (phase 1: zero paid OpenAI calls)
- NEW `v12_ai_provider.py`: AI_PROVIDER='local', CLOUD_AI_ENABLED=False, cloud_allowed().
- `v11_ai_client.py` (fingerprinted, Cole-approved): infer() and probe_access() return
  "Cloud AI disabled" before any network I/O unless cloud_allowed(). Covers the trader worker,
  dry-run probe, ai_exit_replay.py, v11_ai_setup.py, v11_ai_benchmark.py. API key untouched.
- `SPY_V12_TRADER.py`: ai_config forced to None when cloud is not allowed (startup and 30 s reload),
  so no OpenAI worker process is created; logs event `ai_provider`. Engine runs with AI disabled:
  NO new entries; host exits (broker -50% estop, structure/session, option trail 20/15, profit lock) still run.
- `v11_ai_limits.py`: DAILY_DOLLARS 20.0 -> 0.0 (third layer: ledger refuses any reservation).
- Tests: NEW `test_v12_local_only.py` (6 tests incl. no-network proof); `test_v12.py` cap assertion 20 -> 0.
  `python -m unittest test_v12_local_only test_v12` -> 100 OK.
- Verified: infer/probe with the real saved config -> refused, 0 sockets to OpenAI; Ollama
  qwen3:4b-instruct answered in 7.9 s (only socket: 127.0.0.1:11434).

## NOT done yet (phase 2: local model making decisions)
- Local decision bridge (LocalWorker returning V11-AI-PAPER-4 decisions: ENTER only when gate-v1 +
  0.8 ATR anti-chase + local model agree; HOLD by default; EXIT only with reversal backing; fail closed).
- Start-SPY-V12.cmd Ollama auto-start/warm-up.
- Daily trade-count cap / daily-loss stop: none found active in V12 (daily_loss_lock_enabled=False).

## Rollback
Copy files back from `backups\pre-local-only-20261120-0701\` (v11_ai_client.py, v11_ai_limits.py,
SPY_V12_TRADER.py, test_v12.py) while flat, and restart. Or set CLOUD_AI_ENABLED=True and AI_PROVIDER='cloud'
plus DAILY_DOLLARS=20.0. Re-enabling cloud spends money: needs Cole's OK.
