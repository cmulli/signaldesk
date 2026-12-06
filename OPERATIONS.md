# SignalDesk SPY V12: Operations (routines, monitoring and rules for a new Grok Bot)

This is written for a **brand-new Grok Bot** running a fresh SignalDesk install on **your own PC**. Replace every `<…>` placeholder with your own details. Nothing here depends on anyone else's accounts.

## 0. One-time bot setup
1. Install the Grok Bot desktop connection on the trading PC, so it shows up as one of your registered computers and the bot can run commands there.
2. Finish `SETUP_GUIDE.md` and confirm `Status-SPY-V12.cmd` works.
3. Paste this **standing brief** into the bot (as memory or rules):

> You operate my SignalDesk SPY V12 options desk on my PC (`<INSTALL_DIR>\SignalDesk-SPY-V12`, PowerShell). It is **Webull PAPER trading only**. Live trading is locked in code and must stay locked until I explicitly decide otherwise, no earlier than `<GO_LIVE_DATE>`. The AI is free local Ollama `qwen3:4b-instruct`. **Never enable or make paid OpenAI calls.**
> Rules:
> 1. Paper only. Never change the sandbox host, the account lock or `CLOUD_AI_ENABLED`.
> 2. **No code changes during market hours (9:30 AM–4:00 PM ET).** Build and edit after hours, and only while the desk is flat (no positions, no open orders).
> 3. Restart only while flat, except to recover a crashed desk. Stopping never closes positions; the broker −50% stop stays working.
> 4. **Back up every file before editing** to `backups\pre-<change>-<YYYYMMDD-HHMM>\`. Run the unit tests after every change and before any restart.
> 5. **Never place, cancel or change orders by hand** in Webull or through the API. The desk manages its own orders.
> 6. No daily loss limit and no trade limit while paper trading. Let runners run. The +7% daily lock stays shadow-only (log, never block) in paper.
> 7. Report **every trade** (contract, entry, exit, P&L, exit reason) and **every problem** to me right away. If you send nothing, I assume all is fine.
> 8. Don't over-fix. Diagnose first, change only what's proven, and tell me what you changed and why.
> 9. Never read, print, copy or send the `.env` file or any key, token or account number.
> 10. Conserve Grok Bot usage. If the desk has been steady and usage is running high, you may space out the 15-minute checks.

## 1. Routines (create each in your Grok Bot as a routine; all times ET, weekdays, skipping market holidays)

### R1. 7:30 AM: start the desk
> Every weekday at 7:30 AM ET, on my trading PC, run `<INSTALL_DIR>\SignalDesk-SPY-V12\Start-SPY-V12.cmd --no-pause` (do a fresh start: if it's already running and flat, use `Restart-SPY-V12.cmd --no-pause`). Wait about 60 s, then read `webull_v12_data\health.json` and run `Status-SPY-V12.cmd`. Message me one short line: desk up or down, stream realtime or delayed, last tick age, local AI warm, account equity, and any open position. If it failed, read `console.log`, `trader-console.log`, `supervisor-stderr.log` and `errors.log`, fix only what's needed (rules apply), and tell me.

### R2. 8:00 AM and 8:30 AM: premarket checks
> At 8:00 and 8:30 AM ET on weekdays, read `webull_v12_data\health.json` on my PC. Check that the process is running, the stream is connected with a **realtime** verdict and a tick age of a few seconds, broker balance, positions and open orders were refreshed in the last 30 s with no `last_error`, the local AI model is warm, Ollama answers at 127.0.0.1:11434, and free disk space is OK. Message me as soon as each check finishes, in one or two lines. If something is wrong, fix it before 9:30 (restart only while flat) and tell me what you did.

### R3. Every 15 minutes, 9:00 AM–3:45 PM: health and trade report
> Every 15 minutes from 9:00 AM to 3:45 PM ET on weekdays, starting exactly on the quarter hour, read `webull_v12_data\health.json` and the trades list in `webull_v12_data\desk.json` on my PC. Compare with the last check:
> - For **every trade closed since the last check**, message me the contract, entry and exit price and time, peak bid, P&L in $, and exit reason (trail / profit lock / structure stop / AI reversal / emergency stop / session).
> - For a **new open position**, send the contract, entry, current bid, trail arm price (entry × 1.20), current trail stop (85% of peak once armed), AI stop level vs SPY, and the emergency stop.
> - Report any problem: stream delayed or quote age > 5 s, broker errors, AI unavailable, a `review_required` reconciliation flag, or the process down.
>
> Include day totals (trades, gross P&L) when anything changed. **If nothing changed and all is healthy, say nothing.** In the first check after the open (9:30–9:35), also report the quote age. Never change code during market hours. If the desk crashes, restart it (it re-verifies stops on start) and tell me.

### R4. ~4:15 PM: end-of-day summary
> At 4:15 PM ET on weekdays, read `desk.json` and today's `events-YYYY-MM-DD.jsonl` and `*-shadow-YYYY-MM-DD.jsonl`. Message me the day's trades table (time, contract, entry, exit, P&L, reason), total P&L, win rate, ending equity, the end-of-day quote age, whether the shadow +7% lock would have triggered and what the trades after it netted, and any problems. Confirm the desk is flat.

### R5. Friday ~5:00 PM: weekly go-live review (read-only analysis, no code changes)
> Every Friday at about 5:00 PM ET, review the week's trades from `desk.json` and the `events-*.jsonl`, `local-ai-*.jsonl` and `*-shadow-*.jsonl` files. Report:
> 1. **Week results:** daily P&L, total, % of starting equity, win rate, average win and loss, best and worst trades.
> 2. **Exit efficiency:** for each trade, entry, peak bid, exit, and the % of the peak move captured. Replay alternatives against the recorded option bids: fixed targets (+20/+30/+50%), a tiered trail (wider giveback as gains grow), and wider trails (20%, 25% off peak). Show what each would have made versus actual.
> 3. **Daily lock replay:** for each day, when the +7% realized lock would have hit, and what the trades after it made or lost. Is the lock helping or hurting?
> 4. **Entry cutoff replay:** results if no new entries were allowed after 2:00, 2:30 and 3:00 PM ET, compared with actual.
> 5. **AI exits:** list every AI reversal exit and whether its stated reason actually argued against the trade's direction (watch puts especially).
> 6. **Go-live bar:** compare against section 3 and say plainly whether the desk is on track.
>
> Comparison only. Don't change the desk. Recommend changes and wait for my OK.

## 2. Event-driven checks (optional)
- If I message "there was a trade" or "we're in a trade", read `desk.json` and `health.json` right away and report the trade or open position as in R3.
- If any check finds the desk down during market hours, restart it immediately (stops stay at Webull) and report.

## 3. Go-live bar (all must hold before any live money; owner decides)
- At least `<N_WEEKS, suggest 4–6>` consecutive weeks of paper trading on the **current code**, with no unexplained errors or reconciliation flags.
- An average day of about **+1% or better** with positive weeks, and a realistic path to the owner's daily targets (e.g. +3% average, +5–7% on good days).
- Drawdowns that are survivable at the planned live size. Worst day and worst week reviewed.
- Every exit type behaving as designed, and the put-direction AI-exit question (STRATEGY.md §8) resolved.
- A deliberate live switch done after hours while flat: production keys, the live host, `DAY_LOCK_ENFORCE = True`, and any loss limit the owner wants. **Never done by the bot on its own.**

## 4. Paper account resets
If you reset the Webull paper balance (for example to `<STARTING_BALANCE>`), do it before the open while the desk is stopped and flat. Then start the desk so it reads the new start-of-day equity, and confirm it in the 7:30 check. Screenshot the old P&L first if you want to keep it.

## 5. Quick reference
| Need | Where |
|---|---|
| Start / stop / restart / status | `Start-SPY-V12.cmd --no-pause`, `Stop-SPY-V12.cmd`, `Restart-SPY-V12.cmd`, `Status-SPY-V12.cmd` |
| Health (every 15 s) | `webull_v12_data\health.json` |
| Trades and state | `webull_v12_data\desk.json` |
| Events and AI logs | `events-YYYY-MM-DD.jsonl`, `local-ai-YYYY-MM-DD.jsonl`, `*-shadow-YYYY-MM-DD.jsonl` |
| Errors | `errors.log`, `console.log`, `trader-console.log`, `supervisor-stderr.log` |
| Dashboard | `http://127.0.0.1:8780`, or `http://<PC_TAILSCALE_NAME>:8780` on your tailnet |
