# V12 — Monthly P/L calendar (2026-11-24)

Display-only. No strategy, AI, or exit changes.

## What changed
- Added a full Sunday–Saturday P/L calendar at the bottom of the P/L tab, styled like Webull’s calendar.
- Dates sit on their real weekday for the selected month. The view opens on the current ET month and starts a new month automatically on the 1st.
- Weekday tiles show the recorded Webull day P/L from the desk’s equity history. Today is labeled “Today” and uses the live `account_summary.day_pl` already shown on Overview, updating with `/state`.
- Weekends and future days show the date only. Past weekdays with no recorded result show `0.00`. A month total sits above the grid.
- New read-only `/calendar?month=YYYY-MM` endpoint.

## Tests
- `test_desk_ui.js` checks weekday placement for November 2026 and December 2026, and that today’s tile uses the live day P/L.
- `test_v11_new.py` checks the same weekday placement and that amounts come from recorded history.
