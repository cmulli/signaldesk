# V12 change 2026-12-06: remove the old chop filter, runner re-entry watch, and chop filter A

**Why:** both of the older chop filters have been replaced by the live chop-day breakout filter (`CHOP_DAY_BREAK_ENABLED`, plus `DAY_TREND_UPGRADE_ENABLED` and the log-only `CHOP_DAY_SHADOW_UPGRADE` / `CHOP_DAY_SHADOW_DOWNGRADE` fields). Cole approved deleting the log-only mid-range / band rule and its runner re-entry watch at 3:36 PM ET (t40u: "since we have a new chop filter, can all of that just be deleted?"). He then also approved deleting chop filter A (`CHOP_FILTER_A_ENABLED`, already False since 10:57 AM ET Dec 1) and its chopA-shadow logger at 3:42 PM ET. Nothing about the live chop-day filter, the other shadow trackers, or today's early-trigger / early-wake work changed.

**What was removed**

1. **Old chop filter (V12.7 mid-range / band rule) and the runner re-entry watch.** These lived in `v12_chop_shadow.py` (`CHOP_FILTER_MODE='shadow'`; code forced `'live'` back to shadow, no enforcement path). The trader tapped `chop.observe(row)` and `chop.step(now)` and logged would-block / would-reenter rows to `chop-shadow-YYYY-MM-DD.jsonl`. Nightly reader was `chop_shadow_summary.py`. The whole module, the trader hooks, the summary script, and the tests that only covered that logic are gone.

2. **Chop filter A (V12.8 VWAP-cross + 1x-band chase rule) and its chopA-shadow logger.** Flags `CHOP_FILTER_A_*`, `chop_filter_a_eval` / `chop_filter_a_reason`, and the `public_entry_filters` keys for it were removed from `v12_local_rules.py`. The 4-line ENTER hook in `v11_ai_engine.py` that evaluated and could refuse an entry is gone. The `chopA` outcome tracker (`CHOPA_OUTCOME_ENABLED`, `_on_chopa`, `chopA-shadow-*.jsonl` writer) was removed from `v12_shadow_trackers.py`, and `shadow_trackers_summary.py` no longer scores it. Tests that only covered chop filter A were retired.

**What was kept, and why**

- **Live chop-day breakout filter, trend upgrade, and the log-only chop-day shadow upgrade/downgrade fields.** Untouched in `v12_local_rules.py` and still hooked in `v11_ai_engine.py`.
- **`_chop_a_session`** in `v12_local_rules.py`. The name is historical, but the live chop-day filter, trend upgrade, and counter-trend guard (and `test_v12_hni45`) all use this helper. It stayed; only a comment was added so it is not deleted later.
- **Disabled chop guard** (`CHOP_GUARD_ENABLED=False`, `chop_block` in the engine). Not part of this removal.
- **Other shadow trackers, still log-only:** 50/10 trail, 2-pt stretch cap, band tag-and-turn in `v12_shadow_trackers.py`. Bounce / rev2 in `v12_shadow.py` was not touched.
- **Today's other changes:** `AI_BAR_SETTLE_EARLY_WAKE_ENABLED` and the early-trigger shadow (`v12_early_trigger_shadow.py`, `SHADOW_EARLY_*`) are intact.
- **Historical data and docs, left on disk:** `webull_v12_data/chop-shadow-*.jsonl` (6 days, Nov 27-Dec 4), `webull_v12_data/chopA-shadow-*.jsonl` (Nov 30-Dec 6, including today's 7:30 init line), `V12_CHANGELOG_20261126_chop_shadow.md`, `V12_CHANGELOG_20261130_chopA_shadow.md`, and the old read-only replay scripts. Nothing in those log files was deleted or rewritten.
- **Hidden Ollama launch tests** that had been living in `test_v12_chop_shadow.py` were moved to `test_v12_ollama_guard.py` (`OllamaLaunchHidden`, 4 tests) so they were not lost when that file was deleted.
- **`test_v12_chopA_shadow.py` kept its filename** because it also tests the remaining shadow trackers (50/10, 2-pt stretch, band-turn, safety, nightly summary). Only the chop-A-specific classes were retired (15 tests).

**Files changed (backups in `backups\pre-remove-old-chop-filter-20261206-1539\`):**

Deleted (copies in the backup folder):
- `v12_chop_shadow.py`
- `chop_shadow_summary.py`
- `test_v12_chop_shadow.py`

Edited:
- `SPY_V12_TRADER.py` — removed the V12.7 chop-shadow import, `chop.observe`, `chop.step`, and `chop_shadow` identity; comments on the remaining entry-filter / tracker hooks updated. Early-trigger and other shadow taps unchanged.
- `test_v12_ollama_guard.py` — received the 4 hidden-Ollama tests.
- `v12_local_rules.py` — removed chop filter A flags, eval/reason functions, and public-filter keys. `_chop_a_session` and every live/chop-day/early-trigger flag kept.
- `v11_ai_engine.py` — removed the 4-line chop filter A ENTER hook. `chop_block`, day lock, daily safety cap, chop-day break, and chase-15 hooks kept in the same place.
- `v12_shadow_trackers.py` — removed the chopA tracker only. `KINDS` is now `('trail5010', 'stretch2pt', 'bandturn')`.
- `shadow_trackers_summary.py` — scores only those three remaining trackers.
- `test_v12_chopA_shadow.py` — retired ChopFilterAMath, ChopFilterAInEngine, and ChopAOutcome; NightlySummary updated; remaining tracker tests kept.
- `test_v12_hni38_39.py` — `test_live_order_path_untouched` still freezes the fill-fix order path against the HNI-45 pre-change backup, but now excludes the 4 removed chop-A hook lines so that check does not treat this approved deletion as a fill-fix regression.

**Nightly scores:** `python shadow_trackers_summary.py [YYYY-MM-DD]` (V12 folder, venv python). That script no longer prints a chop filter A or old-chop-shadow section. `chop_shadow_summary.py` is gone; use this script alone.

**Tests (full suite, `python -m unittest discover -p "test_*.py"`, venv python):**
- BEFORE (this run, before any of today's deletions): 823 tests, 655 ok, 118 failures + 50 errors (168 pre-existing).
- AFTER: 790 tests, 625 ok, 115 failures + 50 errors.
- 33 tests retired: 18 that only covered the old chop filter / re-entry watch (the other 4 tests in that file were the hidden-Ollama tests, which still run), and 15 that only covered chop filter A.
- The only failures that left the list are the 3 pre-existing stale chopA tests (`test_config_live_by_default`, `test_blocks_call_chasing_above_1x_band_in_chop`, `test_blocks_put_chasing_below_and_not_the_fade_side`), which assumed the flag was still live. No new failures or errors. The remaining 16 tests in `test_v12_chopA_shadow.py`, `test_v12_hni36_fixes` (live chop-day filter), and `test_v12_hni45` (trend upgrade, uses `_chop_a_session`) all pass. `SPY_V12_TRADER.py` py_compile + import (does not run `main`) OK.

**Takes effect:** Monday Dec 7 at the 7:30 AM ET fresh start. The running trader was not restarted (Sunday, still the 10:06 AM ET process). Until then it will keep using the in-memory copy of the old code; after Monday's start it will no longer write new `chop-shadow-*.jsonl` or `chopA-shadow-*.jsonl` rows, and chop filter A cannot come back on without putting the code back.

**Rollback:** restore the files in `backups\pre-remove-old-chop-filter-20261206-1539\` (the original `SPY_V12_TRADER.py` in that folder is the pre-deletion copy; `SPY_V12_TRADER.after-old-chop-removal.py` is the mid-step after only the V12.7 module was removed). Do not copy test logs over live code.