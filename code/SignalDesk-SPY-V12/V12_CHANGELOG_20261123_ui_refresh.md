# V12 changelog: 2026-11-23 dashboard UI refresh (display only)

**Scope:** display only. `desk_v11.html` and `test_desk_ui.js` changed. No trading, AI, broker, or history code changed. `chart_v11.js` is byte-identical (served as `/chart_v11.js?v=20261123c`).
**Backup:** `backups\pre-ui-refresh-20261123-2025\` holds the original `desk_v11.html`, `test_desk_ui.js`, and `chart_v11.js`, plus `protected-sha256.txt` and `pre-edit-ui-sha256.txt`.
**Applied:** after hours while flat (0 positions, 0 open orders). No restart: the desk serves `/` live from disk with `Cache-Control: no-store`.

## Orders tab
- **Summary strip:** Trades today, Record (`10W · 5L`), Realized P/L in green or red, and Working orders. Working turns gold when it is above 0.
- **Active section:** shows only when a position, a pending order, or an open broker order exists. Each holding shows the trail, profit lock, broker emergency stop, and structure stop. When flat, the section is one quiet pill: `No confirmed open position · no working orders`.
- **Segmented toggle:** `Trades` (the default) and `Broker Orders`.
- **Trade rows:** these replace the 10-column table. Each row shows the contract (`SPY 723C ×1`), entry → exit, the ET time span, an exit pill (Trail, Profit lock, AI exit, Structure stop, E-stop, Session close), and right-aligned P/L $ and %. Rows start collapsed. Tap a row to see exact timestamps, contract, lane and entry type, fills, peak bid, gross and net P/L, structure stop, broker e-stop status, buy and sell order IDs, the full exit reason, and the AI thesis. Expanded rows stay open across the 1-second refresh.
- **Earlier trades:** collapsed by default and grouped by day, with a day record and P/L for each day.
- **Broker Orders:** Webull order activity as compact rows, newest first. A status dot marks each row (confirmed, acknowledged, cancel/reconcile, error), with the lane and time underneath. Long broker errors collapse to one line, and you can tap them for the full text.
- **AI decision evidence:** moved into a collapsed panel so it's no longer repeated on each lane card.
- **Empty states:** clean messages for no trades yet today and no broker activity yet.

## Overview
- **Hero:** account value, today's P/L $ and %, SPY mid, VWAP, a one-line status (the full status is under System details), and a Stream / AI / Market health strip.
- **Price chart:** hidden when there are no bars yet, which removes the empty block after hours.
- **AI thinking:** shorter card. The status fits on one line (the full text is on hover), the action badge only appears when there is an action, and Details stays collapsed. Fixed the `vs VWAP` pill reading `VWAP waiting` when the AI snapshot had no VWAP value.
- **Live position & trail:** new on Overview. When flat it is one line: `Flat · no open position · Trail 20/15 · Lock 40/50 · E-stop −50%`, read from `exit_rules`.
- **Account card:** compact 3-column grid (2 columns on phone), with the profit-lock line and sync ages.
- **System details:** the feed line, entry checks, lane checks, setup history, entry attempts, and trend research moved into a collapsed panel.
- Never shows API budget or simulated cash.

## Rules
- Prose paragraphs became 5 key-value cards: Session, Exits, Local AI, Entry checks, Account guards. On phone, each label sits above its value.
- Removed the stale "No broker-held protective stop" text from Rules and from lane cards. V12 uses a Webull-held −50% emergency stop.
- Connection details are collapsed.

## Global
- One dark-emerald palette with consistent card radius, pill badges, tabular numbers, and spacing across all tabs.
- Header: brand plus `V12 · 0DTE paper desk` and the `WEBULL PAPER · Cash ****<WEBULL_ACCOUNT_LAST4>` tag. Removed the long subtitle.
- Connection indicator: a dot with `Live · Updated … ET` when connected. It becomes a full-width amber STALE banner or red DISCONNECTED banner when needed.
- The main tab bar sticks to the top while scrolling. It is full-width on phone.
- No horizontal overflow. Checked with headless Chrome at 390px (iPhone) and 1280px against the live `/state` and `/history` snapshots, flat and with a mock position.

## P/L tab
- Unchanged. Same P/L DOM IDs, classes, and CSS, including the iOS touch-scrub rules (`-webkit-user-select:none`, `user-select:none`, `-webkit-touch-callout:none`, `touch-action:none`) and the `chart_v11.js?v=20261123c` script tag.

## Tests
- `test_desk_ui.js` keeps every existing assertion. Order sub-tabs are now `trades`/`broker`, and decision evidence is asserted in `#closed-evidence`.
- New assertions cover:
  - the summary strip and record
  - trade rows collapsed by default, newest first
  - contract, price, time span, exit pills, and P/L $/%
  - XSS escaping in trade and broker strings
  - expanded rows surviving refresh
  - Trades/Broker toggle and its default
  - the quiet flat pill
  - working-order emphasis and open broker orders
  - empty states
  - the disconnected banner
  - the Overview hero, health strip, and flat position line
  - Rules cards with no stale text and no tables in Orders

## Update: 2026-11-23, 8:48 PM ET. Webull-only P/L headlines (display only)
**Backup:** `backups\pre-webull-pl-only-20261123-2048\` (`desk_v11.html`, `test_desk_ui.js`).
**Why:** Cole saw two different P/L numbers: Webull day P/L `+$404.20` and the gross trade-ledger sum `+$406.00`, which is before fees.
- **Overview top card:** removed the gross `Realized` stat. The only headline is Webull account value plus Webull day P/L (`account_summary.day_pl` / `day_percent`), with `Positions · Working · Trades today` underneath.
- **Overview Account grid:** now shows Account value, **Day P/L (Webull)**, Cash, Settled cash, Options buying power, and Available. Removed the locally computed "Reserved for buys" cell. No gross totals.
- **Orders summary strip:** `Realized` (gross sum) is now **`Day P/L`** from Webull's `account_summary.day_pl`, the same source as the Overview and P/L tab. The Today list header shows a trade count instead of a gross $ total. Earlier-day headers show the day's record only. Each trade row still shows its own fill P/L.
- **AI thinking:** the VWAP pill shows a single value (`VWAP waiting` / `+0.50 above VWAP`), not `vs VWAP VWAP waiting`. The header now has a short badge (`Local · qwen3:4b`, `Setup required`, or `AI unknown`). The full AI status text moved inside Details, so nothing gets cut off mid-word on iPhone.
- `chart_v11.js` and all protected AI/trading files are untouched. The P/L tab is unchanged.
- **Tests:**
  - Overview and Account grid show the Webull value and Webull Day P/L, with no competing `Realized` or gross sum.
  - The Orders strip shows `+$404.20` and not the gross sum.
  - The VWAP pill is never doubled.
  - The AI badge is short and shows `AI unknown` on disconnect.
