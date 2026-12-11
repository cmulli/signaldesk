# SignalDesk V12 — after-close changes 2026-11-25 (HNI-15 / HNI-17)

Backup before edits: backups\pre-afterclose-hni15-17-20261125-1610
Deployed + restarted 16:21 and 16:23 ET (desk flat both times). Python suite 194 OK; UI test PASS.

## Live changes
- chart_v11.js: Webull-style fixed bar width (bars pack left from the session start; empty space on the right fills during
  the day); shaded premarket 7:30-9:30 and after-hours 16:00-18:00 bars (display only, no VWAP/bands on them);
  subtle display-only 200-MA line; zoom/scroll/Live kept. Cache v=20261125a.
- desk_v11.html: quote no-blank fix (uiNum pct, quote gate vs s.now 12s/15s, SPY age vs s.now); AI-down banner and pill.
- SPY_V12_TRADER.py: display-only PRE/ATH bar fetch (v12_ext_bars.py), display-only ma200, health.ai now reports real
  Ollama liveness (ollama_up, checked time, last real reply). Gate-v1, entries, exits, and the no-entry-without-AI rule are unchanged.
- v12_ollama_guard.py (new): live /api/chat checks, supervisor guard thread (tags every 30s, live reply every 5 min,
  restart + re-warm after 2 misses, waits if OllamaSetup.exe is updating). Status: webull_v12_data\ollama-health.json.
- v12_ollama_warm.py / Start / Restart / INSTALL-AND-START: start the Ollama app if needed, wait, confirm
  qwen3:4b-instruct, warm with keep_alive 8h (num_ctx 3072 to match desk calls).
- v12_local_ai.py: warm() only (timeout 240, num_ctx 3072).
- Tests: test_v12_ollama_guard.py (12 new), test_desk_ui.js (new blocks).

## Read-only research (nothing live)
- replay-results\chop-rule-replay-20261125.json/.txt
- replay-results\trend-200ma-replay-20261125.json/.txt (+ -ai-cache.json)
- patches\trend-200ma-gate-options-20261125.patch (NOT applied; all flags off by default)

## Root cause of this morning's Ollama outage
At login, the warm script's `ollama serve` took port 11434 before the Ollama app did. The app then started a pending
auto-update (OllamaSetup.exe /FORCECLOSEAPPLICATIONS), which killed Ollama and did not finish until 08:57. Nothing
restarted Ollama until 10:18. Fix: start the app instead of serve, plus the supervisor guard. Suggestion: turn off
Ollama auto-update (manual setting, not changed).
