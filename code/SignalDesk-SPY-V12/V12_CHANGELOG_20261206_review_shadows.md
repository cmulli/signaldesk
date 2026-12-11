# V12 change 2026-12-06: four review shadows added (log only), four old trackers retired

**Why:** Cole's full review on Dec 6 (OK at 4:10 PM ET: "If this is the best direction you think, that's fine. I want you to take lead on SignalDesk."). The two stop ideas from HNI-46 and the two trail fixes from the trail-shakeout study go in as LOG-ONLY shadows, scored daily against the live desk. The four older log-only trackers he agreed to retire (items 21-24) are removed. **Nothing about live entries, exits, orders, triggers or `v12_triggers.py` changed.**

## Added: `v12_review_shadows.py` (V12.10, log only)

Never asks the AI, never places/cancels/changes an order, never writes engine state, never writes `watch_quotes` (no extra Webull quote requests). Reads only the SPY quote, M1 bars and option quotes already in memory plus the desk's own `buy`/`sell` events. Each shadow has its own switch in `v12_local_rules.py` (False = off at the next start):

| Shadow | Switches | Rule | Log file |
|---|---|---|---|
| trendstop | `SHADOW_TREND_STOP_ENABLED=True`, `SHADOW_TREND_STOP_BUFFER_PTS=0.5` | With-trend trade on a TREND day (live day tag via `chop_day_break_eval`, read-only) that the live structure stop closes: shadow keeps holding with the stop 0.5 SPY pt further away, plus the live +20/15 trail, +40/50 lock, -50% stop and 3:45 session exit. Every other trade = same as live. | `webull_v12_data\trendstop-shadow-YYYY-MM-DD.jsonl` |
| quiettape | `SHADOW_QUIET_TAPE_ENABLED=True`, `SHADOW_QUIET_TAPE_PCT=0.6` | No new entries while the day's range since 09:30 (completed M1 bars + live SPY) is under 0.6% of price. Each real entry tagged `would_block`; blocked trade scores $0. Quiet/active flips also logged. | `quiettape-shadow-YYYY-MM-DD.jsonl` |
| spytrail | `SHADOW_SPY_TRAIL_ENABLED=True`, `SHADOW_SPY_TRAIL_PTS=1.0`, `SHADOW_SPY_TRAIL_BACKSTOP=0.25` | Same +20% arm; sells on a 1.0 SPY-pt retrace from the best SPY since arming, or option bid 25% off peak. | `spytrail-shadow-YYYY-MM-DD.jsonl` |
| closetrail | `SHADOW_CLOSE_TRAIL_ENABLED=True`, `SHADOW_CLOSE_TRAIL_FLOOR=0.25` | Live 15% trail level, but only sells when the last option bid of a minute is at/below it; or at once if bid 25% off peak. | `closetrail-shadow-YYYY-MM-DD.jsonl` |

For spytrail/closetrail: the first moment the shadow would sell while the real trade is open is logged (`*_would_exit`). If the live trail sells first, the shadow keeps holding (`*_continue`) with its own trail plus the shared exits (structure stop, lock, -50%, 3:45). Any other real exit ends the shadow the same way as live. One `*_compare` row per trade: `real_pl`, `shadow_pl`, `delta_vs_live` (gross $, 1 contract). Trail arm/giveback and lock values are read from the live switches.

**Daily score:** `python review_shadows_summary.py [YYYY-MM-DD ...]` (V12 folder, venv python). Prints, per shadow, `live $X -> shadow $Y = +/-$Z (n trades, m changed)` and the changed trades; no date = today ET. Also writes `webull_v12_data\review-shadows-score-YYYY-MM-DD.json`. `--json` prints machine-readable output.

**Offline replay:** `python replay_review_shadows.py YYYY-MM-DD [...] [--out DIR]` drives the same class on a logged day (writes to `replay-results\`, never to `webull_v12_data`). Score it with `python review_shadows_summary.py DATES --folder DIR`.

**Replay Dec 1-4 (37 real trades, live -$292 gross), `replay-results\review-shadows-dec1-4\`:**

| Shadow | Dec 1 | Dec 2 | Dec 3 | Dec 4 | Total | Earlier study, same days |
|---|---|---|---|---|---|---|
| Trend-day wider stop | +$36 | $0 | $0 | +$115 | **+$151** (7 changed) | +$121 (HNI-46 sim; +$209 over Nov 16-Dec 4) |
| Quiet-tape check | +$63 | +$55 | +$43 | -$2 | **+$159** (11 blocked) | +$159 same definition on the box (+$271 over Nov 16-Dec 4); the review's +$129 used a definition that wasn't saved |
| SPY 1.0-pt trail + 25% backstop | +$174 | -$47 | -$14 | +$103 | **+$216** (14 changed) | +$220 (trail study) |
| 1-min close trail + 25% floor | +$1 | -$17 | -$33 | +$4 | **-$45** (13 changed) | +$5 (trail study) |

Limits: logged SPY is about every 10-20 s and post-exit option quotes are sparse, so the live shadows (sub-second stream) will react a bit differently. AI exits after a real exit can't be simulated. A longer shadow hold would in reality have blocked later entries; not modelled. Quiet-tape blocks most opening trades (09:30-10:00) by design. All of these come from one short stretch of days; promote nothing without Cole's OK after at least a week of live-day scores.

## Retired (Cole OK, review items 21-24)

- **Bounce continuation entry + 2.0 ATR reversal exit (rev2)**: `v12_shadow.py` deleted (whole module was these two rules). Wrote `shadow-YYYY-MM-DD.jsonl`.
- **50/10 tiered trail, 2-pt stretch cap, band tag-and-turn**: `v12_shadow_trackers.py` deleted (only these three remained after the chop-A removal earlier today), plus its nightly reader `shadow_trackers_summary.py`.
- Tests that only covered them: `test_v12_shadow.py`, `test_v12_chopA_shadow.py` (28 tests).
- Trader hooks removed from `SPY_V12_TRADER.py`: `shadow.step(...)`, `trackers.on_ai_result(...)`, `trackers.step(...)`, `trackers.observe(...)`, and the `shadow_rules` / `shadow_trackers` identity fields (replaced by `review_shadows`).
- **Historical logs kept untouched:** `shadow-*.jsonl`, `trail5010-shadow-*.jsonl`, `stretch2pt-shadow-*.jsonl`, `bandturn-shadow-*.jsonl` and the old changelogs.

## Files

Backups (pre-change copies of every edited or deleted file): `backups\pre-review-shadows-20261206-1619\`.

- New: `v12_review_shadows.py`, `review_shadows_summary.py`, `replay_review_shadows.py`, `test_v12_review_shadows.py` (15 tests).
- Edited: `SPY_V12_TRADER.py` (hooks swapped as above; both new calls wrapped in try/except, like the early-trigger shadow), `v12_local_rules.py` (9 new SHADOW_* switches only, under the early-trigger block).
- Deleted: `v12_shadow.py`, `v12_shadow_trackers.py`, `shadow_trackers_summary.py`, `test_v12_shadow.py`, `test_v12_chopA_shadow.py`.
- Not touched: `v12_triggers.py`, `v11_ai_engine.py`, `v11_ai_limits.py`, `v12_ai_provider.py`, `.env`, every hash-pinned AI file, the early-trigger shadow and bar early-wake work.

## Checks

- Full suite (`python -m unittest discover -p "test_*.py"`, venv): BEFORE 790 tests, 115 failures, 50 errors. AFTER 777 tests (790 - 28 retired + 15 new), 115 failures, 50 errors. The failure/error list is identical line for line (159 unique entries both runs): no new failures, none fixed.
- `py_compile` on all 127 .py files: 0 errors. `import SPY_V12_TRADER` (does not run main) and `import v12_review_shadows`: OK.
- Hash-pinned files: not edited (LastWriteTime unchanged: client Nov 20, policy Nov 19, wire Nov 15). Note: `v11_ai_saved_test.MODEL_SOURCE_SHA256` already does not match `v11_ai_client.py`, `v11_ai_wire.py`, `v11_ai_policy.py` (it pins the Nov 1 report); features and chart match. That mismatch predates today.

**Takes effect:** Monday Dec 7 at the 7:30 AM ET fresh start. The running trader (10:06 AM ET process) was not restarted and keeps its in-memory copy of the old code until then.

**Rollback:** copy the files in `backups\pre-review-shadows-20261206-1619\` back and delete the four new files; or set any `SHADOW_*_ENABLED = False` to turn one shadow off at the next start.
