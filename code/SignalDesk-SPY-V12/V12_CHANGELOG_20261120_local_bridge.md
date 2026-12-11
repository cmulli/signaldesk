# V12 changelog 2026-11-20 ~07:15 ET: local Ollama decision bridge (phase 2)

## What
- NEW `v12_local_ai.py`: `LocalWorker` (same interface as v11_ai_worker.Worker) asks local Ollama
  (qwen3:4b-instruct, short shadow.py prompt, keep_alive 8h, 11 s timeout) and returns a
  V11-AI-PAPER-4 decision checked with v11_ai_policy.validate (invalid -> safe WAIT/HOLD).
  - Flat: ENTER only if gate-v1 (trigger, no conflict, not >4 ATR stretched, no RSI extreme) AND
    0.8 M1-ATR anti-chase AND local model ENTER same side with conf >= 60. Gate no -> WAIT, no model call.
    Contract: 0DTE, strike nearest SPY. Stop: supplied loss-side structure level -/+ $0.05 (nearest
    >= 0.5 ATR, <= 3 ATR). Zone: mid +/- $0.08 ($0.16 wide). 1 contract (host qty=1).
  - Held: HOLD (host exits: broker -50% estop, structure/session, trail 20/15, profit lock 40/50).
    Model asked only if exit_evidence shows >= 1.0 M1-ATR pullback off best + EMA9-through or
    close-beyond-prior-bar against; local EXIT honoured only then.
  - Ollama down/timeout/invalid on a flat setup -> ok=False -> no entry (5 s backoff); held -> HOLD.
  - Logs every decision to `webull_v12_data/local-ai-YYYY-MM-DD.jsonl`.
- `v12_ai_provider.py`: `LOCAL_DECISIONS_ENABLED = True` (False = AI off, no entries).
- `SPY_V12_TRADER.py`: local mode builds LocalWorker (no key needed), keeps it across the 30 s
  config reload, bypasses the API-budget snapshot skip and engine budget gate in local mode only,
  skips the OpenAI probe in dry run. Cloud path still hard-off (phase 1).
- NEW `v12_ollama_warm.py` + `Start-SPY-V12.cmd`: start Ollama if needed and warm the model (non-fatal).
- NEW `test_v12_local_bridge.py` (15 tests), `replay_local_bridge.py` (real-Ollama read-only replay).
- No daily trade-count cap, no daily loss stop (none in V12; none added).

## Evidence
- `python -m unittest test_v12 test_v12_local_only test_v12_local_bridge` -> 115 OK.
- Replay 2026-11-19 (374 minutes, real Ollama): gate passed 10x, local agreed 10/10 -> 10 valid ENTERs,
  0 invalid, 1 Ollama timeout (-> no entry), latency avg 4.6 s / max 9.2 s, only socket 127.0.0.1:11434.
  Gate blocks: 282 no trigger, 75 stretched, a few anti-chase.

## Rollback
- Entries off fast: `LOCAL_DECISIONS_ENABLED = False` in v12_ai_provider.py, restart while flat.
- Full: copy files from `backups\pre-local-bridge-20261120-0706\` back while flat and restart.
