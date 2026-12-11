# V12 changelog — November 23, 2026 (after close)

## P/L chart redesign (display only)

Rebuilt the Performance tab chart to match Webull’s clean 1M look, using only recorded Webull equity observations. No trading, order, or AI logic was changed. History still begins with the first recorded snapshot on November 15, 2026; no pre-November 15 or weekend values were invented.

- Multi-day ranges (1W, 1M, 6M, 1Y, YTD) now plot one end-of-day close per recorded New York date, spaced evenly, so night and weekend calendar gaps no longer squash each session into a skinny spike.
- 1D stays intraday: trailing and leading flat after-hours tails are trimmed, gaps longer than 30 minutes are compressed, and dense samples are downsampled with last-value-per-bucket points (no bucket high/low needles). If a longer range has only one recorded day, it falls back to that day’s intraday curve.
- Added an Account Value / P&L / P&L% pill switcher (Account Value is the default). Mode changes update the headline, axes, baseline, current-value pill, and tooltip.
- Right-side Y-axis uses clean round ticks, a dashed start-of-range baseline (or $0 / 0% in P/L modes), a current-value pill on the latest reading, and a smooth emerald (or red) gradient fill under a continuous 2px line.
- Bottom labels are evenly spaced recorded dates (or session times on 1D) and skip labels that would collide on a phone.
- Hover and touch show a vertical hairline, a glowing dot, and a compact tooltip with the ET date or time, account value, and $ / % change from the start of the selected range.
- Replaced the three-line V11 technical footer (“History starts with this V11 installation,” bucket highs/lows, account observation counts) with a single-row strip: period change, today’s change, and start equity.

## Files

- `v11_history.py` — daily-close and last-value aggregation for `/history` only. Recording is unchanged.
- `chart_v11.js`, `desk_v11.html` — new chart rendering, mode switcher, and layout.
- `test_desk_ui.js`, `test_v11_new.py` — coverage for the new series, modes, ticks, and footer.

## Safety

Fingerprinted AI files, `v11_ai_limits.py`, `v12_ai_provider.py`, `v12_local_ai.py`, and `v12_local_rules.py` were not edited. Backup: `backups\pre-pl-chart-redesign-20261123-1856`.

## Polish pass (evening, after close)

Fixed two visual issues from the first live look at the rebuilt chart.

- Header no longer shows two `Today` lines. `renderPL` had been writing today’s change into both `#pl-today-line` and `#pl-metrics` on every render (including live `/state` polls), and the second line used unsigned `$` / `%`. On 1D there is now a single signed `Today +$… · +…%` line. On 1W and longer, the primary line is the selected period (`1W +$… · +…%`, `1M +$… · +…%`, and so on) with a single signed `Today` line underneath.
- Leftmost X-axis labels no longer clip (`:30 AM`, cut-off `Nov 15`). The first label is left-aligned at the plot’s left edge and the last is right-aligned at the plot’s right edge.
- Cache-busting: the desk loads `/chart_v11.js?v=20261123b` so a normal reload picks up the new script.

Backup: `backups\pre-pl-chart-polish-20261123-1954`.

## iOS touch-scrub polish (evening)

Dragging a finger across the P/L chart on iPhone was starting native text selection (blue highlight and drag handles) from the Today line across the canvas.

- The canvas only handled `pointermove` and had `touch-action: pan-y`, which does not call `preventDefault()` on iOS touch, so WebKit treated the gesture as a text selection.
- The P/L card, header, and canvas now use `user-select: none`, `-webkit-user-select: none`, `-webkit-touch-callout: none`, and a transparent tap highlight. The canvas uses `touch-action: none` so a finger drag scrubs the chart; page scrolling still works when touching outside the canvas.
- `touchstart` / `touchmove` are registered with `{passive:false}` and call `preventDefault()`. The crosshair and header update to the scrubbed point (time, value, and change). `touchend` / `touchcancel` clear the crosshair and restore the resting header. `selectstart` and `contextmenu` on the canvas are suppressed so a long-press does not select text or open a menu. Mode and range buttons are unchanged.
- Cache-bust: `/chart_v11.js?v=20261123c`.

Backup: `backups\pre-pl-touch-fix-20261123-2000`.
