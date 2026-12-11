# V12 change 2026-12-06: fill-fix reprice can transmit (bug fix)

**Why:** On Dec 4 at 1:06 PM ET, two SPY 728 put entries were cancelled as `AI entry decision expired` at +8.07s and +8.11s with zero fills. The 8-second fill-fix window (HNI-45, live since Dec 3, Cole-approved) was working. The 3-second reprice that window exists to allow was not: all four amends were dropped as `Command expired during final validation; not transmitted`. Investigation: `/workspace/signaldesk-handoff-work/fillfix-boundary/REPORT.md`.

This is a **bug fix** that restores the intended Dec 3 fill-fix behavior. It does not change stops, size, triggers, or when the desk is allowed to enter.

## Cause

`Engine.send_order` (`v11_ai_engine.py`) extended only `entry_deadline` to `sent_at + 8`. `setup_expires_at` stayed at decision+3s. Buy place/replace still puts both clocks into `valid_until` (`v11_transmission.py` 22-23). Decision and send happen on the same tick, so the first reprice (issued a few tens of milliseconds after `sent_at + 3`) already had `valid_until` in the past. The worker skipped the amend (`v11_broker.py` 326-327). The original limit then sat unmarketable until the 8s cancel.

Every buy reprice on Dec 3-4 failed this check (5 attempts). The 11:34 trade still filled on the original limit; the 1:06 pair did not. Realistic missed-trade estimate if the first 1:06 reprice had gone out: about -$34 (20% premium stop), uncertain -$30 to -$50. One missed trade, not two (the second ENTER would not have been sent). Not a missed winner.

`v11_ai_engine.py` is not hash-validated (`v11_ai_saved_test.py` pins only `v11_ai_client.py`, `v11_ai_wire.py`, `v11_ai_policy.py`, `v11_ai_features.py`, `v11_ai_chart.py`).

## Change

In `v11_ai_engine.py` `send_order` (lines 146-150), extend **`setup_expires_at` the same way as `entry_deadline`**:

```
window=now+FILL_FIX_SHADOW_WINDOW_SECONDS  # 8.0
pending['entry_deadline']=max(pending['entry_deadline'], window)
pending['setup_expires_at']=max(pending.get('setup_expires_at', 0), window)
```

`v11_transmission.py` was left alone. After this extend, a 3s reprice's `valid_until` is capped by quote freshness and the 8s `entry_deadline`, not the old decision+3s timer. A replace at or after `entry_deadline` still expires.

Takes effect at the Dec 7 7:30 ET fresh start. Trader was not restarted.

## Files

Backup: `backups\pre-fillfix-reprice-20261206-1625\`.

- Edited: `v11_ai_engine.py` (the three lines above in `send_order`).
- Tests: `test_v12_hni45.py` — existing `test_send_order_extends_deadline_for_buys_only` now also asserts `setup_expires_at`; added `test_reprice_at_3s_passes_validation_past_deadline_still_expires` (3s reprice passes `v11_transmission.validate` / the worker's final-validation check; a replace at `entry_deadline` still expires).
- Not touched: `v11_transmission.py`, `v11_ai_limits.py`, `v12_ai_provider.py`, `.env`, every hash-pinned AI file, `v12_triggers.py`, `SPY_V12_TRADER.py`.

## Checks

- New FillFix tests: 3 run, all ok.
- Full suite: **778 tests, 115 failures, 50 errors**. Failure/error list identical to tonight's 777-test baseline (review-shadows run at 4:20 PM ET). The new test passed.
- `python -m compileall` of desk `.py` (excluding `backups` / `__pycache__`): ok.

## Monday 9:35 proof that amends transmit

In `webull_v12_data\events-2026-12-07.jsonl`, after a working buy whose ask moves up, look for a `replace_intent` then `buy_transmission_checked` with `"op": "replace"`, followed by `broker_result` with `"op": "replace"`, `"ok": true`, `"skipped": false`. That is the success line.

The pre-fix failure line is `broker_result` with `"op": "replace"`, `"ok": false`, `"skipped": true`, `"error": "Command expired during final validation; not transmitted"`. If that still appears on a 3s buy amend inside the 8s window, the fix did not take effect.
