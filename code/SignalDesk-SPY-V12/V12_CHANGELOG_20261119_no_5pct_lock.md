# 2026-11-19 13:26 ET - removed AI prompt 5% flat profit lock
Cole approved. The AI prompt (v11_ai_policy.py) told the AI the host enforces a '5% reconciled-flat profit lock'; the host lock is off, but the AI self-blocked from 10:41 on (day +5.91%), missing the 11:44-12:06 drop (731.7 to 717.55).
Replaced with: 'There is no daily profit lock: a green day never blocks a new entry; judge each setup on its merits.'
test_v113_lossless_prices expectation updated; its '20% initial premium' failure was already there. test_v12: 94 OK.
Backup: backups\pre-remove-5pct-lock-20261119-1326. Rollback: copy v11_ai_policy.py back, restart while flat.
