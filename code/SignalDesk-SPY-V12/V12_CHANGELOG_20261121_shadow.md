# V12.5 shadow rules (2026-11-21 16:30 ET, Cole approved; LOG ONLY, no orders)
New: v12_shadow.py, test_v12_shadow.py. Edited: SPY_V12_TRADER.py (3 lines: import + Shadow, shadow.step after evaluate_market, 'shadow_rules' in release_identity).
Flags (v12_shadow.py): SHADOW_BOUNCE_ENABLED=True, BOUNCE_LIVE_ENABLED=False (no live path wired), SHADOW_REV2_ENABLED=True, REV2_PULL_ATR=2.0.
Log: webull_v12_data\shadow-YYYY-MM-DD.jsonl (shadow_bounce_entry / shadow_bounce_exit / shadow_rev2_would_exit / shadow_rev2_compare / shadow_error).
Only side effect: the shadow bounce contract is added to watch_quotes so its quote is polled.
Tests: 127 OK (115 existing + 12 new). Backup: backups\pre-shadow-20261121-1630\SPY_V12_TRADER.py
Rollback: set both SHADOW_* flags False (restart flat), or copy the backup SPY_V12_TRADER.py back (v12_shadow.py then unused).
